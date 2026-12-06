import type * as FsModule from "node:fs"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

const mocks = vi.hoisted(() => ({
  execFile: vi.fn(),
  existsSync: vi.fn(() => true),
  rmSync: vi.fn(),
  readFileSync: vi.fn((filePath?: string) => {
    if (typeof filePath === "string" && filePath.endsWith("asyncapi.json")) {
      return JSON.stringify({ asyncapi: "3.0.0", channels: { chat: {} } })
    }
    return JSON.stringify({ bin: { "openapi-ts": "bin/openapi-ts.js" } })
  }),
  resolve: vi.fn((specifier: string) => {
    if (specifier === "@hey-api/openapi-ts/package.json") {
      return "/fake/node_modules/@hey-api/openapi-ts/package.json"
    }
    return `/fake/node_modules/${specifier}/package.json`
  }),
}))

vi.mock("node:child_process", () => ({
  default: { execFile: mocks.execFile },
  execFile: mocks.execFile,
}))

vi.mock("node:fs", async () => {
  const actual = await vi.importActual<typeof FsModule>("node:fs")
  return {
    ...actual,
    default: {
      ...actual.default,
      existsSync: mocks.existsSync,
      readFileSync: mocks.readFileSync,
      rmSync: mocks.rmSync,
    },
    existsSync: mocks.existsSync,
    readFileSync: mocks.readFileSync,
    rmSync: mocks.rmSync,
  }
})

vi.mock("node:module", () => ({
  default: { createRequire: vi.fn(() => ({ resolve: mocks.resolve })) },
  createRequire: vi.fn(() => ({ resolve: mocks.resolve })),
}))

vi.mock("../../src/shared/emit-page-props-types.js", () => ({
  emitPagePropsTypes: vi.fn(() => Promise.resolve(false)),
}))

vi.mock("../../src/shared/emit-schemas-types.js", () => ({
  emitSchemasTypes: vi.fn(() => Promise.resolve(false)),
}))

vi.mock("../../src/shared/emit-channels-types.js", () => ({
  emitChannelsTypes: vi.fn(() => Promise.resolve(true)),
}))

vi.mock("../../src/shared/emit-static-props-types.js", () => ({
  emitStaticPropsTypes: vi.fn(() => Promise.resolve(false)),
}))

import { execFile } from "node:child_process"

import type { TypeGenCoreConfig, TypeGenLogger } from "../../src/shared/typegen-core"
import { findOpenApiTsConfig, resolveDefaultSdkClientPlugin, resolveHeyApiBin, runHeyApiGeneration, runTypeGeneration } from "../../src/shared/typegen-core"

function mockExecFileSuccess(): void {
  mocks.execFile.mockImplementation((...args: unknown[]) => {
    const callback = args.findLast((arg) => typeof arg === "function") as ((error: Error | null, stdout: string, stderr: string) => void) | undefined
    callback?.(null, "", "")
    return {} as ReturnType<typeof execFile>
  })
}

function mockExecFileFailure(error: Error): void {
  mocks.execFile.mockImplementation((...args: unknown[]) => {
    const callback = args.findLast((arg) => typeof arg === "function") as ((error: Error | null, stdout: string, stderr: string) => void) | undefined
    callback?.(error, "", "")
    return {} as ReturnType<typeof execFile>
  })
}

function createConfig(overrides: Partial<TypeGenCoreConfig> = {}): TypeGenCoreConfig {
  return {
    projectRoot: "/home/user/project",
    openapiPath: "openapi.json",
    output: "src/generated",
    pagePropsPath: "inertia-pages.json",
    routesPath: "routes.json",
    generateSdk: true,
    generateZod: false,
    generatePageProps: false,
    generateSchemas: false,
    sdkClientPlugin: "@hey-api/client-fetch",
    ...overrides,
  }
}

describe("resolveDefaultSdkClientPlugin", () => {
  it("uses fetch for all modes", () => {
    expect(resolveDefaultSdkClientPlugin({ mode: "hybrid" })).toBe("@hey-api/client-fetch")
    expect(resolveDefaultSdkClientPlugin({ mode: "spa" })).toBe("@hey-api/client-fetch")
    expect(resolveDefaultSdkClientPlugin({ inertiaMode: true })).toBe("@hey-api/client-fetch")
  })
})

describe("typegen-core", () => {
  let logger: TypeGenLogger

  beforeEach(() => {
    vi.clearAllMocks()
    vi.stubEnv("LITESTAR_VITE_RUNTIME", "node")
    vi.stubEnv("LITESTAR_VITE_INSTALL_CMD", undefined)
    mocks.existsSync.mockReturnValue(true)
    mocks.readFileSync.mockImplementation((filePath?: string) => {
      if (typeof filePath === "string" && filePath.endsWith("asyncapi.json")) {
        return JSON.stringify({ asyncapi: "3.0.0", channels: { chat: {} } })
      }
      return JSON.stringify({ bin: { "openapi-ts": "bin/openapi-ts.js" } })
    })
    mocks.resolve.mockImplementation((specifier: string) => {
      if (specifier === "@hey-api/openapi-ts/package.json") {
        return "/fake/node_modules/@hey-api/openapi-ts/package.json"
      }
      return `/fake/node_modules/${specifier}/package.json`
    })
    mockExecFileSuccess()
    logger = {
      info: vi.fn(),
      warn: vi.fn(),
      error: vi.fn(),
    }
  })

  afterEach(() => {
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
  })

  it("resolves the locally installed hey-api binary from package.json", () => {
    expect(resolveHeyApiBin("/home/user/project")).toEqual({
      binPath: "/fake/node_modules/@hey-api/openapi-ts/bin/openapi-ts.js",
    })
  })

  it("ignores Bun's auto-install cache when the project has no local generator", () => {
    vi.stubGlobal("process", { ...process, versions: { ...process.versions, bun: "1.3.12" } })
    mocks.existsSync.mockReturnValue(false)

    expect(resolveHeyApiBin("/home/user/project")).toBeNull()
    expect(mocks.resolve).not.toHaveBeenCalled()
  })

  it("finds a Bun workspace generator hoisted to an ancestor node_modules", () => {
    vi.stubGlobal("process", { ...process, versions: { ...process.versions, bun: "1.3.12" } })
    mocks.existsSync.mockImplementation((filePath: string) => filePath === "/home/user/node_modules/@hey-api/openapi-ts/package.json")

    expect(resolveHeyApiBin("/home/user/project")).toEqual({
      binPath: "/home/user/node_modules/@hey-api/openapi-ts/bin/openapi-ts.js",
    })
  })

  it("runs local hey-api through execFile even when Bun is the executor", async () => {
    const config = createConfig({ executor: "bun" })

    await runHeyApiGeneration(config, null, ["@hey-api/typescript"], logger)

    expect(execFile).toHaveBeenCalledWith(
      process.execPath,
      ["/fake/node_modules/@hey-api/openapi-ts/bin/openapi-ts.js", "-i", "openapi.json", "-o", "src/generated/api", "--plugins", "@hey-api/typescript"],
      {
        cwd: "/home/user/project",
      },
      expect.any(Function),
    )
  })

  it("runs fallback hey-api through npm exec with an explicit package and binary", async () => {
    mocks.resolve.mockImplementation((specifier: string) => {
      if (specifier === "@hey-api/openapi-ts/package.json") {
        throw new Error("Cannot find module")
      }
      return `/fake/node_modules/${specifier}/package.json`
    })

    await runHeyApiGeneration(createConfig(), null, ["@hey-api/typescript"], logger)

    expect(execFile).toHaveBeenCalledWith(
      "npm",
      [
        "exec",
        "--yes",
        "--package",
        "@hey-api/openapi-ts@0.99.0",
        "--package",
        "typescript@6.0.3",
        "--",
        "openapi-ts",
        "-i",
        "openapi.json",
        "-o",
        "src/generated/api",
        "--plugins",
        "@hey-api/typescript",
      ],
      {
        cwd: "/home/user/project",
      },
      expect.any(Function),
    )
  })

  it.each([false, true])("reports Bun's install command and retries after installation (Zod: %s)", async (generateZod) => {
    mocks.existsSync.mockImplementation((filePath: string) => filePath.endsWith("openapi.json"))
    mocks.resolve.mockImplementation(() => {
      throw new Error("Cannot find module")
    })
    const cache = {
      shouldRunOpenApiTs: vi.fn(() => Promise.resolve(true)),
      updateOpenApiTsCache: vi.fn(() => Promise.resolve()),
      shouldRegeneratePageProps: vi.fn(() => Promise.resolve(false)),
      updatePagePropsCache: vi.fn(() => Promise.resolve()),
    }
    const config = createConfig({ executor: "bun", generateZod })
    const command = `@hey-api/openapi-ts not installed - run: bun add -d @hey-api/openapi-ts@0.99.0 typescript@6.0.3${generateZod ? " zod" : ""}`

    const failed = await runTypeGeneration(config, { cache, logger })

    expect(failed.errors).toEqual([command])
    expect(failed.generated).toBe(false)
    expect(logger.error).toHaveBeenCalledWith(expect.stringContaining(command))
    expect(execFile).not.toHaveBeenCalled()
    expect(cache.updateOpenApiTsCache).not.toHaveBeenCalled()

    mocks.resolve.mockImplementation((specifier: string) => `/fake/node_modules/${specifier}`)

    const retried = await runTypeGeneration(config, { cache, logger })

    expect(retried.errors).toEqual([])
    expect(retried.generatedFiles).toEqual(["src/generated/api"])
    expect(execFile).toHaveBeenCalledExactlyOnceWith(
      process.execPath,
      expect.arrayContaining(["/fake/node_modules/@hey-api/openapi-ts/bin/openapi-ts.js"]),
      { cwd: "/home/user/project" },
      expect.any(Function),
    )
    expect(cache.updateOpenApiTsCache).toHaveBeenCalledTimes(1)
  })

  it("reports errors from a local generator without replacing them with the install hint", async () => {
    mockExecFileFailure(new Error("Custom generator plugin not installed"))

    const result = await runTypeGeneration(createConfig({ executor: "bun" }), { logger })

    expect(result.errors).toEqual(["Custom generator plugin not installed"])
    expect(execFile).toHaveBeenCalledTimes(1)
  })

  it("classifies missing hey-api as a blocking error", async () => {
    mocks.resolve.mockImplementation(() => {
      throw new Error("Cannot find module")
    })
    mockExecFileFailure(new Error("@hey-api/openapi-ts not installed"))

    const result = await runTypeGeneration(createConfig(), { logger })

    expect(result.errors).toHaveLength(1)
    expect(result.errors[0]).toContain("@hey-api/openapi-ts not installed")
    expect(result.warnings).toEqual([])
    expect(logger.error).toHaveBeenCalledWith(expect.stringContaining("@hey-api/openapi-ts not installed"))
  })

  it("includes zod in the install hint when zod generation is enabled", async () => {
    mocks.resolve.mockImplementation(() => {
      throw new Error("Cannot find module")
    })
    mockExecFileFailure(new Error("@hey-api/openapi-ts not installed"))

    const result = await runTypeGeneration(createConfig({ generateZod: true }), { logger })

    expect(result.errors[0]).toContain("@hey-api/openapi-ts@0.99.0 typescript@6.0.3 zod")
  })

  it("skips SDK generation when openapi.json does not exist", async () => {
    mocks.existsSync.mockImplementation((filePath: string) => !filePath.endsWith("openapi.json"))

    const result = await runTypeGeneration(createConfig(), { logger })

    expect(execFile).not.toHaveBeenCalled()
    expect(result.generated).toBe(false)
  })

  it("detects hey-api config with JavaScript module extensions", () => {
    mocks.existsSync.mockImplementation((filePath: string) => filePath.endsWith("openapi-ts.config.mjs"))

    expect(findOpenApiTsConfig("/home/user/project")).toBe("/home/user/project/openapi-ts.config.mjs")
  })

  it("prefers TypeScript hey-api config over JavaScript variants", () => {
    mocks.existsSync.mockImplementation((filePath: string) => filePath.endsWith("openapi-ts.config.ts") || filePath.endsWith("openapi-ts.config.mjs"))

    expect(findOpenApiTsConfig("/home/user/project")).toBe("/home/user/project/openapi-ts.config.ts")
  })

  it("resolves absolute output directory correctly in cache options", async () => {
    mocks.existsSync.mockImplementation((filePath: string) => filePath.endsWith("openapi.json"))
    const shouldRunOpenApiTs = vi.fn(() => Promise.resolve(false))
    const cache = {
      shouldRunOpenApiTs,
      updateOpenApiTsCache: vi.fn(() => Promise.resolve()),
      shouldRegeneratePageProps: vi.fn(() => Promise.resolve(false)),
      updatePagePropsCache: vi.fn(() => Promise.resolve()),
    }
    const config = createConfig({
      output: "/custom/absolute/output",
    })

    await runTypeGeneration(config, { cache, logger })

    expect(shouldRunOpenApiTs).toHaveBeenCalledWith(
      "/home/user/project/openapi.json",
      null,
      expect.objectContaining({
        outputPaths: ["/custom/absolute/output/api/types.gen.ts"],
      }),
    )
  })

  it("invokes emitChannelsTypes when asyncapiPath exists and generateChannels is enabled", async () => {
    mocks.existsSync.mockImplementation((filePath: string) => filePath.endsWith("asyncapi.json"))
    const { emitChannelsTypes } = await import("../../src/shared/emit-channels-types.js")

    const config = createConfig({
      asyncapiPath: "asyncapi.json",
      channelsTsPath: "custom-channels.ts",
      generateChannels: true,
    })

    const result = await runTypeGeneration(config, { logger })
    expect(emitChannelsTypes).toHaveBeenCalledWith("/home/user/project/asyncapi.json", "src/generated", "custom-channels.ts", "/home/user/project", logger, {
      asyncapi: "3.0.0",
      channels: { chat: {} },
    })
    expect(result.generatedFiles).toContain("custom-channels.ts")
  })

  it("skips channels.ts when the asyncapi document has no channels", async () => {
    mocks.existsSync.mockImplementation((filePath: string) => filePath.endsWith("asyncapi.json"))
    mocks.readFileSync.mockImplementation((filePath?: string) => {
      if (typeof filePath === "string" && filePath.endsWith("asyncapi.json")) {
        return JSON.stringify({ asyncapi: "3.0.0", channels: {} })
      }
      return JSON.stringify({ bin: { "openapi-ts": "bin/openapi-ts.js" } })
    })
    const { emitChannelsTypes } = await import("../../src/shared/emit-channels-types.js")
    vi.mocked(emitChannelsTypes).mockClear()

    const config = createConfig({
      asyncapiPath: "asyncapi.json",
      channelsTsPath: "custom-channels.ts",
      generateChannels: true,
    })

    const result = await runTypeGeneration(config, { logger })
    expect(emitChannelsTypes).not.toHaveBeenCalled()
    expect(result.generatedFiles).not.toContain("custom-channels.ts")
    expect(result.skippedFiles).toContain("custom-channels.ts")
    expect(result.errors).toEqual([])
  })
})
