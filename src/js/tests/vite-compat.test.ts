import { describe, expect, it } from "vitest"
import {
  assertVite7Plus,
  buildBundlerOptions,
  buildInputOptions,
  bundlerOptionKey,
  hasBundlerOutputOverride,
  hmrServerConfig,
  isVite7Plus,
  isVite81Plus,
  isVite8Plus,
  mergeDefinedHmrOptions,
  resolveUserBuildInput,
  viteMajor,
} from "../src/shared/vite-compat"

// Vite 8+ uses Rolldown (`rolldownOptions`); Vite 7 uses Rollup (`rollupOptions`).
const bundlerKey = isVite8Plus ? "rolldownOptions" : "rollupOptions"
const otherBundlerKey = isVite8Plus ? "rollupOptions" : "rolldownOptions"

describe("vite-compat", () => {
  describe("buildInputOptions", () => {
    it("places input under the version-appropriate bundler key", () => {
      expect(buildInputOptions("app.ts")).toEqual({ [bundlerKey]: { input: "app.ts" } })
    })

    it("handles array inputs", () => {
      expect(buildInputOptions(["app.ts", "admin.ts"])).toEqual({ [bundlerKey]: { input: ["app.ts", "admin.ts"] } })
    })

    it("returns an empty fragment for undefined input", () => {
      expect(buildInputOptions(undefined)).toEqual({})
    })
  })

  describe("resolveUserBuildInput", () => {
    it("returns undefined for undefined build config", () => {
      expect(resolveUserBuildInput(undefined)).toBeUndefined()
    })

    it("reads from the version-appropriate key", () => {
      expect(resolveUserBuildInput({ [bundlerKey]: { input: "app.ts" } })).toBe("app.ts")
    })

    it("falls back to the other bundler key for configs carried across a Vite major", () => {
      expect(resolveUserBuildInput({ [otherBundlerKey]: { input: "legacy.ts" } })).toBe("legacy.ts")
    })
  })

  describe("buildBundlerOptions", () => {
    it("wraps options under the version-appropriate bundler key", () => {
      expect(buildBundlerOptions({ input: "app.ts", treeshake: true })).toEqual({ [bundlerKey]: { input: "app.ts", treeshake: true } })
    })
  })

  describe("bundlerOptionKey and hasBundlerOutputOverride", () => {
    it("returns the active bundler options key", () => {
      expect(bundlerOptionKey()).toBe(bundlerKey)
    })

    it("detects output dir or file overrides across both bundler option keys", () => {
      expect(hasBundlerOutputOverride({})).toBe(false)
      expect(hasBundlerOutputOverride({ [bundlerKey]: { output: {} } })).toBe(false)
      expect(hasBundlerOutputOverride({ [bundlerKey]: { output: { dir: "custom" } } })).toBe(true)
      expect(hasBundlerOutputOverride({ [otherBundlerKey]: { output: [{ file: "bundle.js" }] } })).toBe(true)
    })
  })

  describe("hmrServerConfig", () => {
    it("wraps network options under server.ws on Vite 8.1+", () => {
      expect(hmrServerConfig({ clientPort: 1 })).toEqual(isVite81Plus ? { ws: { clientPort: 1 } } : { hmr: { clientPort: 1 } })
    })
  })

  describe("mergeDefinedHmrOptions", () => {
    it("ignores undefined values while later defined sources win", () => {
      expect(mergeDefinedHmrOptions({ path: "vite-hmr", host: "default" }, { path: undefined, host: "explicit" })).toEqual({
        path: "vite-hmr",
        host: "explicit",
      })
    })

    it("preserves deliberate falsy and null values", () => {
      expect(mergeDefinedHmrOptions({ enabled: true }, { enabled: false, port: 0, path: "", server: null })).toEqual({
        enabled: false,
        port: 0,
        path: "",
        server: null,
      })
    })
  })

  describe("version floor", () => {
    it("recognizes Vite 7+ runtime baseline", () => {
      expect(isVite7Plus).toBe(true)
      expect(viteMajor).toBeGreaterThanOrEqual(7)
      expect(() => assertVite7Plus(7)).not.toThrow()
      expect(() => assertVite7Plus(8)).not.toThrow()
    })

    it("throws a descriptive error when Vite major version is below 7", () => {
      expect(() => assertVite7Plus(6)).toThrow("litestar-vite-plugin requires Vite >= 7.0.0, but running Vite is 6.x")
      expect(() => assertVite7Plus(5)).toThrow("litestar-vite-plugin requires Vite >= 7.0.0, but running Vite is 5.x")
    })
  })
})
