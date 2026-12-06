import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { detectExecutor, resolveInstallHint, resolvePackageExecutor, resolvePackageExecutorArgv } from "../src/install-hint"
import fixtureData from "./__fixtures__/executor-argv-parity.json"

// Mock fs module
vi.mock("node:fs", () => ({
  default: {
    existsSync: vi.fn(() => false),
    readFileSync: vi.fn(() => "{}"),
  },
  existsSync: vi.fn(() => false),
  readFileSync: vi.fn(() => "{}"),
}))

import fs from "node:fs"

describe("executor argv parity fixture", () => {
  it.each(fixtureData.cases)("$label", (testCase) => {
    const options = testCase.package_name ? { packageSpec: testCase.package_name, binName: testCase.binary } : {}
    const args = testCase.package_name ? [] : [testCase.binary]
    expect(resolvePackageExecutorArgv(args, testCase.executor, options)).toEqual(testCase.js)
  })
})

describe("install-hint", () => {
  const originalEnv = { ...process.env }

  beforeEach(() => {
    vi.resetModules()
    vi.mocked(fs.existsSync).mockReturnValue(false)
    vi.mocked(fs.readFileSync).mockReturnValue("{}")
    process.env = { ...originalEnv }
    process.env.LITESTAR_VITE_RUNTIME = undefined
    process.env.LITESTAR_VITE_INSTALL_CMD = undefined
    process.env.LITESTAR_VITE_CONFIG_PATH = undefined
  })

  afterEach(() => {
    process.env = originalEnv
    vi.clearAllMocks()
  })

  describe("detectExecutor", () => {
    it("returns node by default when no lockfiles exist", () => {
      expect(detectExecutor()).toBe("node")
    })

    it("returns bun when bun.lockb exists", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes("bun.lockb"))

      expect(detectExecutor()).toBe("bun")
    })

    it("returns bun when bun.lock exists", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes("bun.lock") && !String(p).includes("bun.lockb"))

      expect(detectExecutor()).toBe("bun")
    })

    it("returns pnpm when pnpm-lock.yaml exists", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes("pnpm-lock.yaml"))

      expect(detectExecutor()).toBe("pnpm")
    })

    it("returns yarn when yarn.lock exists", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes("yarn.lock"))

      expect(detectExecutor()).toBe("yarn")
    })

    it("returns deno when deno.lock exists", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes("deno.lock"))

      expect(detectExecutor()).toBe("deno")
    })

    it("returns deno when deno.json exists without deno.lock", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).endsWith("deno.json"))

      expect(detectExecutor()).toBe("deno")
    })

    it("returns deno when deno.jsonc exists without deno.lock", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).endsWith("deno.jsonc"))

      expect(detectExecutor()).toBe("deno")
    })

    it("prefers deno over pnpm when both markers exist (parity with Python detect_runtime_marker)", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).endsWith("deno.json") || String(p).endsWith("pnpm-lock.yaml"))

      expect(detectExecutor()).toBe("deno")
    })

    it("returns node when package-lock.json exists", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).endsWith("package-lock.json"))

      expect(detectExecutor()).toBe("node")
    })

    it("falls back to package.json packageManager when no lockfile exists", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).endsWith("package.json"))
      vi.mocked(fs.readFileSync).mockReturnValue(JSON.stringify({ packageManager: "pnpm@9.1.0" }))

      expect(detectExecutor()).toBe("pnpm")
    })

    it("reads executor from .litestar.json", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes(".litestar.json"))
      vi.mocked(fs.readFileSync).mockReturnValue(JSON.stringify({ executor: "bun" }))

      expect(detectExecutor()).toBe("bun")
    })

    it("prioritizes env var over .litestar.json", () => {
      process.env.LITESTAR_VITE_RUNTIME = "pnpm"
      vi.mocked(fs.existsSync).mockReturnValue(true)
      vi.mocked(fs.readFileSync).mockReturnValue(JSON.stringify({ executor: "bun" }))

      expect(detectExecutor()).toBe("pnpm")
    })

    it("prioritizes .litestar.json over lockfiles", () => {
      vi.mocked(fs.existsSync).mockReturnValue(true)
      vi.mocked(fs.readFileSync).mockReturnValue(JSON.stringify({ executor: "yarn" }))

      expect(detectExecutor()).toBe("yarn")
    })
  })

  describe("resolveInstallHint", () => {
    it("returns npm install by default", () => {
      const hint = resolveInstallHint()

      expect(hint).toBe("npm install -D @hey-api/openapi-ts")
    })

    it("returns npm install for custom package", () => {
      const hint = resolveInstallHint("some-package")

      expect(hint).toBe("npm install -D some-package")
    })

    it("handles multiple packages", () => {
      const hint = resolveInstallHint("@hey-api/openapi-ts zod")

      expect(hint).toBe("npm install -D @hey-api/openapi-ts zod")
    })

    it("handles multiple package specs without losing deno npm prefixes", () => {
      process.env.LITESTAR_VITE_RUNTIME = "deno"

      const hint = resolveInstallHint(["@hey-api/openapi-ts@0.99.0", "typescript@6.0.3"])

      expect(hint).toBe("deno add -d npm:@hey-api/openapi-ts@0.99.0 npm:typescript@6.0.3")
    })

    it("returns bun add for bun runtime", () => {
      process.env.LITESTAR_VITE_RUNTIME = "bun"

      const hint = resolveInstallHint()

      expect(hint).toBe("bun add -d @hey-api/openapi-ts")
    })

    it("returns bun add for BUN runtime (case insensitive)", () => {
      process.env.LITESTAR_VITE_RUNTIME = "BUN"

      const hint = resolveInstallHint()

      expect(hint).toBe("bun add -d @hey-api/openapi-ts")
    })

    it("normalizes explicit executor arguments", () => {
      expect(resolveInstallHint("@hey-api/openapi-ts", " BUN ")).toBe("bun add -d @hey-api/openapi-ts")
      expect(resolvePackageExecutorArgv(["--version"], " BUN ", { packageSpec: "@hey-api/openapi-ts@0.99.0" })).toEqual(["bunx", "@hey-api/openapi-ts@0.99.0", "--version"])
    })

    it("returns deno add for deno runtime", () => {
      process.env.LITESTAR_VITE_RUNTIME = "deno"

      const hint = resolveInstallHint()

      expect(hint).toBe("deno add -d npm:@hey-api/openapi-ts")
    })

    it("returns pnpm add for pnpm runtime", () => {
      process.env.LITESTAR_VITE_RUNTIME = "pnpm"

      const hint = resolveInstallHint()

      expect(hint).toBe("pnpm add -D @hey-api/openapi-ts")
    })

    it("returns yarn add for yarn runtime", () => {
      process.env.LITESTAR_VITE_RUNTIME = "yarn"

      const hint = resolveInstallHint()

      expect(hint).toBe("yarn add -D @hey-api/openapi-ts")
    })

    it("uses LITESTAR_VITE_INSTALL_CMD when set", () => {
      process.env.LITESTAR_VITE_INSTALL_CMD = "custom-install"

      const hint = resolveInstallHint()

      expect(hint).toBe("custom-install -D @hey-api/openapi-ts")
    })

    it("uses LITESTAR_VITE_INSTALL_CMD with custom package", () => {
      process.env.LITESTAR_VITE_INSTALL_CMD = "custom-install"

      const hint = resolveInstallHint("my-package")

      expect(hint).toBe("custom-install -D my-package")
    })

    it("trims whitespace from LITESTAR_VITE_INSTALL_CMD", () => {
      process.env.LITESTAR_VITE_INSTALL_CMD = "  custom-install  "

      const hint = resolveInstallHint()

      expect(hint).toBe("custom-install -D @hey-api/openapi-ts")
    })

    it("ignores empty LITESTAR_VITE_INSTALL_CMD", () => {
      process.env.LITESTAR_VITE_INSTALL_CMD = "   "

      const hint = resolveInstallHint()

      expect(hint).toBe("npm install -D @hey-api/openapi-ts")
    })

    it("prioritizes LITESTAR_VITE_RUNTIME over LITESTAR_VITE_INSTALL_CMD", () => {
      process.env.LITESTAR_VITE_RUNTIME = "bun"
      process.env.LITESTAR_VITE_INSTALL_CMD = "custom-install"

      const hint = resolveInstallHint()

      // Runtime takes precedence
      expect(hint).toBe("bun add -d @hey-api/openapi-ts")
    })

    it("handles unknown runtime as npm", () => {
      process.env.LITESTAR_VITE_RUNTIME = "unknown-runtime"

      const hint = resolveInstallHint()

      expect(hint).toBe("npm install -D @hey-api/openapi-ts")
    })

    it("detects bun from lockfile when no env var set", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes("bun.lockb"))

      const hint = resolveInstallHint()

      expect(hint).toBe("bun add -d @hey-api/openapi-ts")
    })

    it("reads from .litestar.json when available", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes(".litestar.json"))
      vi.mocked(fs.readFileSync).mockReturnValue(JSON.stringify({ executor: "pnpm" }))

      const hint = resolveInstallHint()

      expect(hint).toBe("pnpm add -D @hey-api/openapi-ts")
    })
  })

  describe("resolvePackageExecutor", () => {
    it("returns npx by default", () => {
      const executor = resolvePackageExecutor("@hey-api/openapi-ts -i schema.json")

      expect(executor).toBe("npx @hey-api/openapi-ts -i schema.json")
    })

    it("returns bunx for bun runtime", () => {
      process.env.LITESTAR_VITE_RUNTIME = "bun"

      const executor = resolvePackageExecutor("@hey-api/openapi-ts")

      expect(executor).toBe("bunx @hey-api/openapi-ts")
    })

    it("returns bunx for BUN runtime (case insensitive)", () => {
      process.env.LITESTAR_VITE_RUNTIME = "BUN"

      const executor = resolvePackageExecutor("@hey-api/openapi-ts")

      expect(executor).toBe("bunx @hey-api/openapi-ts")
    })

    it("returns deno run for deno runtime", () => {
      process.env.LITESTAR_VITE_RUNTIME = "deno"

      const executor = resolvePackageExecutor("@hey-api/openapi-ts")

      expect(executor).toBe("deno run -A npm:@hey-api/openapi-ts")
    })

    it("returns pnpm dlx for pnpm runtime", () => {
      process.env.LITESTAR_VITE_RUNTIME = "pnpm"

      const executor = resolvePackageExecutor("@hey-api/openapi-ts")

      expect(executor).toBe("pnpm dlx @hey-api/openapi-ts")
    })

    it("returns yarn dlx for yarn runtime", () => {
      process.env.LITESTAR_VITE_RUNTIME = "yarn"

      const executor = resolvePackageExecutor("@hey-api/openapi-ts")

      expect(executor).toBe("yarn dlx @hey-api/openapi-ts")
    })

    it("prefers explicit executor over env var", () => {
      process.env.LITESTAR_VITE_RUNTIME = "yarn"

      const executor = resolvePackageExecutor("@hey-api/openapi-ts", "bun")

      expect(executor).toBe("bunx @hey-api/openapi-ts")
    })

    it("uses env var when executor is undefined", () => {
      process.env.LITESTAR_VITE_RUNTIME = "pnpm"

      const executor = resolvePackageExecutor("@hey-api/openapi-ts", undefined)

      expect(executor).toBe("pnpm dlx @hey-api/openapi-ts")
    })

    it("uses detected executor when executor is empty string", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes("pnpm-lock.yaml"))

      const executor = resolvePackageExecutor("@hey-api/openapi-ts", "")

      // Empty string triggers lockfile detection
      expect(executor).toBe("pnpm dlx @hey-api/openapi-ts")
    })

    it("handles unknown runtime as npx", () => {
      process.env.LITESTAR_VITE_RUNTIME = "unknown-runtime"

      const executor = resolvePackageExecutor("@hey-api/openapi-ts")

      expect(executor).toBe("npx @hey-api/openapi-ts")
    })

    it("handles unknown explicit executor as npx", () => {
      const executor = resolvePackageExecutor("@hey-api/openapi-ts", "unknown")

      expect(executor).toBe("npx @hey-api/openapi-ts")
    })

    it("works with package command containing arguments", () => {
      process.env.LITESTAR_VITE_RUNTIME = "bun"

      const executor = resolvePackageExecutor("@hey-api/openapi-ts -i /path/to/schema.json -o src/types -c @hey-api/client-fetch")

      expect(executor).toBe("bunx @hey-api/openapi-ts -i /path/to/schema.json -o src/types -c @hey-api/client-fetch")
    })

    it("handles 'node' as explicit executor (default)", () => {
      const executor = resolvePackageExecutor("@hey-api/openapi-ts", "node")

      expect(executor).toBe("npx @hey-api/openapi-ts")
    })

    it("detects bun from lockfile when no env var set", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes("bun.lockb"))

      const executor = resolvePackageExecutor("@hey-api/openapi-ts")

      expect(executor).toBe("bunx @hey-api/openapi-ts")
    })

    it("reads from .litestar.json when available", () => {
      vi.mocked(fs.existsSync).mockImplementation((p) => String(p).includes(".litestar.json"))
      vi.mocked(fs.readFileSync).mockReturnValue(JSON.stringify({ executor: "yarn" }))

      const executor = resolvePackageExecutor("@hey-api/openapi-ts")

      expect(executor).toBe("yarn dlx @hey-api/openapi-ts")
    })
  })

  describe("resolvePackageExecutorArgv", () => {
    it("returns argv for node package execution without shell joining", () => {
      expect(resolvePackageExecutorArgv(["@hey-api/openapi-ts@0.99.0", "-i", "schema.json"])).toEqual(["npx", "@hey-api/openapi-ts@0.99.0", "-i", "schema.json"])
    })

    it("uses npm exec package/bin argv when an explicit package spec is provided", () => {
      expect(
        resolvePackageExecutorArgv(["-i", "schema.json"], "node", {
          packageSpec: "@hey-api/openapi-ts@0.99.0",
          binName: "openapi-ts",
        }),
      ).toEqual(["npm", "exec", "--yes", "--package", "@hey-api/openapi-ts@0.99.0", "--", "openapi-ts", "-i", "schema.json"])
    })

    it("installs all fallback packages with npm exec", () => {
      expect(
        resolvePackageExecutorArgv(["-i", "schema.json"], "node", {
          packageSpec: "@hey-api/openapi-ts@0.99.0",
          additionalPackageSpecs: ["typescript@6.0.3"],
          binName: "openapi-ts",
        }),
      ).toEqual(["npm", "exec", "--yes", "--package", "@hey-api/openapi-ts@0.99.0", "--package", "typescript@6.0.3", "--", "openapi-ts", "-i", "schema.json"])
    })

    it("installs all fallback packages with pnpm and yarn", () => {
      const options = {
        packageSpec: "@hey-api/openapi-ts@0.99.0",
        additionalPackageSpecs: ["typescript@6.0.3"],
        binName: "openapi-ts",
      }

      expect(resolvePackageExecutorArgv(["--help"], "pnpm", options)).toEqual([
        "pnpm",
        "dlx",
        "--package=@hey-api/openapi-ts@0.99.0",
        "--package=typescript@6.0.3",
        "openapi-ts",
        "--help",
      ])
      expect(resolvePackageExecutorArgv(["--help"], "yarn", options)).toEqual(["yarn", "dlx", "-p", "@hey-api/openapi-ts@0.99.0", "-p", "typescript@6.0.3", "openapi-ts", "--help"])
    })

    it("rejects multi-package fallbacks for bun", () => {
      expect(() =>
        resolvePackageExecutorArgv(["--help"], "bun", {
          packageSpec: "@hey-api/openapi-ts@0.99.0",
          additionalPackageSpecs: ["typescript@6.0.3"],
          binName: "openapi-ts",
        }),
      ).toThrow("bunx supports a single package")
    })

    it("preserves Deno's argv for fallback specs", () => {
      const options = {
        packageSpec: "@hey-api/openapi-ts@0.99.0",
        additionalPackageSpecs: ["typescript@6.0.3"],
        binName: "openapi-ts",
      }

      expect(resolvePackageExecutorArgv(["--help"], "deno", options)).toEqual(["deno", "run", "-A", "npm:@hey-api/openapi-ts@0.99.0", "--help"])
      expect(
        resolvePackageExecutorArgv(["openapi-ts", "-i", "schema.json"], "deno", {
          packageSpec: "@hey-api/openapi-ts",
          additionalPackageSpecs: ["@hey-api/client-fetch"],
        }),
      ).toEqual(["deno", "run", "-A", "npm:@hey-api/openapi-ts", "-i", "schema.json"])
    })

    it("uses Bun's package flag when the package and binary names differ", () => {
      const args = ["--file", "/app root/hey api.ts", "--file", "/app root/hey api.ts"]

      expect(
        resolvePackageExecutorArgv(args, "bun", {
          packageSpec: "litestar-vite-plugin@0.34.0",
          binName: "litestar-vite-typegen",
        }),
      ).toEqual(["bunx", "--package", "litestar-vite-plugin@0.34.0", "litestar-vite-typegen", ...args])
    })

    it("returns package-manager specific argv without changing resolvePackageExecutor string output", () => {
      expect(resolvePackageExecutorArgv(["@hey-api/openapi-ts@0.99.0", "--file", "openapi-ts.config.ts"], "pnpm")).toEqual([
        "pnpm",
        "dlx",
        "@hey-api/openapi-ts@0.99.0",
        "--file",
        "openapi-ts.config.ts",
      ])
      expect(resolvePackageExecutorArgv(["@hey-api/openapi-ts@0.99.0"], "bun")).toEqual(["bunx", "@hey-api/openapi-ts@0.99.0"])
      expect(resolvePackageExecutorArgv(["@hey-api/openapi-ts@0.99.0"], "yarn")).toEqual(["yarn", "dlx", "@hey-api/openapi-ts@0.99.0"])
    })

    it("keeps package-manager fallback argv compatible with explicit package specs", () => {
      const options = { packageSpec: "@hey-api/openapi-ts@0.99.0", binName: "openapi-ts" }

      expect(resolvePackageExecutorArgv(["--file", "openapi-ts.config.ts"], "pnpm", options)).toEqual([
        "pnpm",
        "dlx",
        "@hey-api/openapi-ts@0.99.0",
        "--file",
        "openapi-ts.config.ts",
      ])
      expect(resolvePackageExecutorArgv(["--file", "openapi-ts.config.ts"], "bun", options)).toEqual(["bunx", "@hey-api/openapi-ts@0.99.0", "--file", "openapi-ts.config.ts"])
      expect(resolvePackageExecutorArgv(["--file", "openapi-ts.config.ts"], "yarn", options)).toEqual([
        "yarn",
        "dlx",
        "@hey-api/openapi-ts@0.99.0",
        "--file",
        "openapi-ts.config.ts",
      ])
      expect(resolvePackageExecutorArgv(["--file", "openapi-ts.config.ts"], "deno", options)).toEqual([
        "deno",
        "run",
        "-A",
        "npm:@hey-api/openapi-ts@0.99.0",
        "--file",
        "openapi-ts.config.ts",
      ])
    })

    it("uses the package binary path for deno when package name and bin differ", () => {
      expect(
        resolvePackageExecutorArgv(["--verbose"], "deno", {
          packageSpec: "litestar-vite-plugin",
          binName: "litestar-vite-typegen",
        }),
      ).toEqual(["deno", "run", "-A", "npm:litestar-vite-plugin/litestar-vite-typegen", "--verbose"])
    })
  })
})
