import fs from "node:fs"
import { createServer as createTcpServer } from "node:net"
import os from "node:os"
import path from "node:path"
import { build, createServer } from "vite"
import { afterEach, describe, expect, it, vi } from "vitest"

import litestar from "../src"
import { buildBundlerOptions } from "../src/shared/vite-compat"
import { readTauriTarget } from "../src/tauri"

describe("Vite configs", () => {
  it.each(["../vitest.config.ts", "../src/dev-server/vite.config.ts", "../src/server-starting/vite.config.ts"])("%s uses ESM-native directory paths", (relativePath) => {
    const configPath = path.resolve(import.meta.dirname, relativePath)
    const config = fs.readFileSync(configPath, "utf-8")

    expect(config).toContain("import.meta.dirname")
    expect(config).not.toContain("__dirname")
  })
})

describe("Tauri target", () => {
  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it("builds an isolated Tauri frontend through the Vite plugin", async () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-")))
    try {
      const outDir = path.join(root, "native-dist")
      const webDir = path.join(root, "web-dist")
      const publicDir = path.join(root, "public")
      fs.mkdirSync(publicDir)
      fs.mkdirSync(webDir)
      fs.writeFileSync(path.join(webDir, "web.txt"), "keep web output")
      fs.writeFileSync(path.join(publicDir, ".litestar.json"), "private")
      fs.writeFileSync(path.join(root, "index.html"), '<div id="app"></div><script type="module" src="/main.js"></script>')
      fs.mkdirSync(path.join(root, "src"))
      fs.writeFileSync(path.join(root, "src", "marker.js"), "export const marker = import.meta.env.LITESTAR_TARGET")
      fs.writeFileSync(path.join(root, "main.js"), 'import { marker } from "@/marker.js"; document.querySelector("#app").textContent = marker')
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [webDir, publicDir] }))
      await build({ configFile: false, root, logLevel: "silent", plugins: litestar({ input: ["main.js"], types: false }) })

      const html = fs.readFileSync(path.join(outDir, "index.html"), "utf8")
      expect(html).toMatch(/src="\.\/assets\//)
      expect(fs.readdirSync(outDir).toSorted()).toEqual(["assets", "index.html"])
      expect(fs.readFileSync(path.join(webDir, "web.txt"), "utf8")).toBe("keep web output")
      const [asset] = fs.readdirSync(path.join(outDir, "assets"))
      expect(asset).toBeDefined()
      expect(fs.readFileSync(path.join(outDir, "assets", asset ?? ""), "utf8")).toContain("tauri")
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it.each([{ port: 45001 }, { strictPort: false }, { host: "0.0.0.0" }])("rejects mismatching final Vite development settings (%o)", async (server) => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-")))
    try {
      fs.writeFileSync(path.join(root, "index.html"), '<div id="app"></div>')
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir: path.join(root, "native-dist"), protectedPaths: [], devUrl: "http://127.0.0.1:45000" }))
      await expect(createServer({ configFile: false, root, server, plugins: litestar({ input: ["main.js"], types: false }) })).rejects.toThrow(
        "resolved Vite scheme, host and strict port",
      )
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it("validates the native public tree without deleting the web output", async () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-")))
    try {
      const publicDir = path.join(root, "native-public")
      const outDir = path.join(root, "native-dist")
      const webMarker = path.join(outDir, "web.txt")
      fs.mkdirSync(publicDir)
      fs.mkdirSync(outDir)
      fs.writeFileSync(webMarker, "keep web output")
      fs.writeFileSync(path.join(publicDir, ".litestar.json"), "private")
      fs.writeFileSync(path.join(root, "index.html"), '<div id="app"></div>')
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [], publicDir }))
      const nativeConfig = { configFile: false as const, root, logLevel: "silent" as const }
      await expect(build({ ...nativeConfig, plugins: litestar({ input: ["main.js"], types: false }) })).rejects.toThrow("cannot be packaged")
      fs.rmSync(path.join(publicDir, ".litestar.json"))
      await expect(build({ ...nativeConfig, build: { outDir }, plugins: litestar({ input: ["main.js"], types: false }) })).rejects.toThrow(
        "separate from sources and the web output",
      )
      expect(fs.readFileSync(webMarker, "utf8")).toBe("keep web output")
      fs.rmSync(webMarker)
      fs.writeFileSync(path.join(publicDir, "asset.txt"), "native public")
      await build({ ...nativeConfig, plugins: litestar({ input: ["main.js"], types: false }) })
      expect(fs.readFileSync(path.join(outDir, "asset.txt"), "utf8")).toBe("native public")
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it("refuses to switch ports when the declared Tauri development port is busy", async () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-")))
    const listener = createTcpServer()
    try {
      const port = await new Promise<number>((resolve, reject) => {
        listener.once("error", reject).listen(0, "127.0.0.1", () => {
          const address = listener.address()
          if (!address || typeof address === "string") reject(new Error("Expected a TCP address"))
          else resolve(address.port)
        })
      })
      fs.writeFileSync(path.join(root, "index.html"), '<div id="app"></div>')
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir: path.join(root, "native-dist"), protectedPaths: [], devUrl: `http://127.0.0.1:${port}` }))
      const vite = await createServer({ configFile: false, root, logLevel: "silent", plugins: litestar({ input: ["main.js"], types: false }) })
      try {
        await expect(vite.listen()).rejects.toThrow("is already in use")
      } finally {
        await vite.close()
      }
    } finally {
      await new Promise<void>((resolve) => listener.close(() => resolve()))
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it("claims only an empty Tauri output and tracks the directory's identity", async () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-")))
    try {
      const outDir = path.join(root, "native-dist")
      const marker = path.join(outDir, "user.txt")
      fs.mkdirSync(outDir)
      fs.writeFileSync(marker, "keep unrelated files")
      fs.writeFileSync(path.join(root, "index.html"), "<main>Native</main>")
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [] }))
      const input = { configFile: false as const, root, logLevel: "silent" as const, plugins: litestar({ input: ["main.js"], types: false }) }

      await expect(build(input)).rejects.toThrow("unowned")
      expect(fs.readFileSync(marker, "utf8")).toBe("keep unrelated files")
      fs.rmSync(marker)

      await build(input)
      const stale = path.join(outDir, "stale.txt")
      fs.writeFileSync(stale, "from an earlier build")
      await build(input)
      expect(fs.existsSync(stale)).toBe(false)

      fs.renameSync(outDir, path.join(root, "other-output"))
      fs.mkdirSync(outDir)
      fs.writeFileSync(marker, "cannot inherit ownership")
      await expect(build(input)).rejects.toThrow("unowned")
      expect(fs.readFileSync(marker, "utf8")).toBe("cannot inherit ownership")
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it("rejects a concurrent Tauri build and permits a retry after completion", async () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-")))
    const entered = Promise.withResolvers<void>()
    const release = Promise.withResolvers<void>()
    let first: ReturnType<typeof build> | undefined
    try {
      const outDir = path.join(root, "native-dist")
      fs.writeFileSync(path.join(root, "index.html"), "<main>Native</main>")
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [] }))
      const input = { configFile: false as const, root, logLevel: "silent" as const }
      const plugins = () => litestar({ input: ["main.js"], types: false })
      first = build({
        ...input,
        plugins: [
          ...plugins(),
          {
            name: "pause-native-build",
            async generateBundle() {
              entered.resolve()
              await release.promise
            },
          },
        ],
      })
      await Promise.race([entered.promise, first])
      await expect(build({ ...input, plugins: plugins() })).rejects.toThrow("already building")
      release.resolve()
      await first
      fs.writeFileSync(path.join(root, "index.html"), '<script type="module" src="/missing.js"></script>')
      await expect(build({ ...input, plugins: plugins() })).rejects.toThrow(/missing\.js/)
      fs.writeFileSync(path.join(root, "index.html"), "<main>Native</main>")
      await build({ ...input, plugins: plugins() })
    } finally {
      release.resolve()
      await first?.catch(() => {})
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it("rejects Vite environment output overrides before cleanup", async () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-")))
    try {
      const outDir = path.join(root, "native-dist")
      const untouched = path.join(root, "other")
      const marker = path.join(untouched, "user.txt")
      fs.mkdirSync(untouched)
      fs.writeFileSync(marker, "keep unrelated files")
      fs.writeFileSync(path.join(root, "index.html"), "<main>Native</main>")
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [] }))
      const input = { configFile: false as const, root, logLevel: "silent" as const, plugins: litestar({ input: ["main.js"], types: false }) }
      await expect(
        build({
          ...input,
          environments: { client: { build: { outDir: untouched } } },
        }),
      ).rejects.toThrow("Tauri builds require the dedicated output directory")
      await expect(
        build({
          ...input,
          environments: { client: { build: buildBundlerOptions({ output: [{ dir: untouched }] }) } },
        }),
      ).rejects.toThrow("Tauri builds require the dedicated output directory")
      expect(fs.readFileSync(marker, "utf8")).toBe("keep unrelated files")
      await expect(
        build({
          ...input,
          environments: { extra: { build: { outDir: untouched } } },
        }),
      ).rejects.toThrow("extra Vite build environments")
      expect(fs.existsSync(outDir)).toBe(false)
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it("audits the packaged files after ordinary Vite write hooks complete", async () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-")))
    try {
      const outDir = path.join(root, "native-dist")
      fs.writeFileSync(path.join(root, "index.html"), "<main>Native</main>")
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [] }))
      const plugins = () => litestar({ input: ["main.js"], types: false })
      const input = { configFile: false as const, root, logLevel: "silent" as const }
      await expect(
        build({
          ...input,
          plugins: [
            ...plugins(),
            {
              name: "write-extra-artifact",
              async writeBundle() {
                await fs.promises.writeFile(path.join(outDir, "manifest.json"), "{}")
              },
            },
          ],
        }),
      ).rejects.toThrow("cannot be packaged")
      await build({ ...input, plugins: plugins() })
      expect(fs.readdirSync(outDir)).toEqual(["index.html"])
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it("validates Tauri security guards, Inertia rejection, and normalized dev server settings", async () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-guards-")))
    try {
      const outDir = path.join(root, "native-dist")
      const nativePublic = path.join(root, "native-public")
      fs.mkdirSync(nativePublic)
      fs.writeFileSync(path.join(nativePublic, "robots.txt"), "User-agent: *\n")
      fs.writeFileSync(path.join(root, "index.html"), "<main>Native</main>")

      vi.stubEnv("LITESTAR_VITE_TAURI", "{not-json")
      expect(() => readTauriTarget()).toThrow("invalid Tauri target")

      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root }))
      expect(() => readTauriTarget()).toThrow("invalid Tauri target")

      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root: "", outDir, protectedPaths: [] }))
      expect(() => readTauriTarget()).toThrow("invalid Tauri target")

      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir: "", protectedPaths: [] }))
      expect(() => readTauriTarget()).toThrow("invalid Tauri target")

      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [], devUrl: "http://0.0.0.0:1420" }))
      expect(() => litestar({ input: ["main.js"], types: false })).toThrow("Tauri build.devUrl must be an explicit http or https origin")

      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [] }))
      expect(() => litestar({ input: ["main.js"], inertiaMode: true, types: false })).toThrow("standalone SPA")

      const plugins = litestar({ input: ["main.js"], types: false })
      expect(plugins.map((plugin) => plugin.name)).not.toContain("litestar-static-props")

      fs.writeFileSync(path.join(root, "index.html"), "<main>{{ csrf_token }}</main>")
      await expect(build({ configFile: false, root, logLevel: "silent", plugins: litestar({ input: ["main.js"], types: false }) })).rejects.toThrow("standalone HTML")

      fs.writeFileSync(path.join(root, "index.html"), "<main>Native</main>")
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [], publicDir: nativePublic }))
      await build({
        configFile: false,
        root,
        logLevel: "silent",
        build: { copyPublicDir: false, outDir: "" },
        plugins: litestar({ input: ["main.js"], types: false }),
      })
      expect(fs.readFileSync(path.join(outDir, "robots.txt"), "utf8")).toBe("User-agent: *\n")

      const tcp = createTcpServer()
      await new Promise<void>((resolve) => tcp.listen(0, "127.0.0.1", resolve))
      const address = tcp.address()
      const port = typeof address === "object" && address ? address.port : 1420
      await new Promise<void>((resolve) => tcp.close(() => resolve()))

      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [], devUrl: `http://127.0.0.1:${port}` }))
      const server = await createServer({
        configFile: false,
        root,
        logLevel: "silent",
        server: { host: "127.0.0.1", port, origin: `http://127.0.0.1:${port}/`, strictPort: true },
        plugins: litestar({ input: ["main.js"], types: false }),
      })
      try {
        const result = await new Promise<{ statusCode: number; body: string; nextCalled: boolean }>((resolve) => {
          let statusCode = 0
          let body = ""
          server.middlewares(
            { method: "GET", originalUrl: "/.litestar.json", url: "/.litestar.json", headers: { host: `127.0.0.1:${port}` } } as never,
            {
              get statusCode() {
                return statusCode
              },
              set statusCode(code: number) {
                statusCode = code
              },
              setHeader() {},
              getHeader() {
                return undefined
              },
              end(chunk?: string) {
                body = chunk ?? ""
                resolve({ statusCode, body, nextCalled: false })
              },
            } as never,
            () => {
              resolve({ statusCode, body, nextCalled: true })
            },
          )
        })
        expect(result.nextCalled).toBe(false)
        expect(result.statusCode).toBe(404)
        expect(result.body).toBe("Not Found")
      } finally {
        await server.close()
      }
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it("preserves original build error when lock directory was already removed", async () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-lock-")))
    try {
      const outDir = path.join(root, "native-dist")
      const lockDir = path.join(root, ".native-dist.litestar-vite-tauri.lock")
      fs.writeFileSync(path.join(root, "index.html"), "<main>Native</main>")
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [] }))
      await expect(
        build({
          configFile: false,
          root,
          logLevel: "silent",
          plugins: [
            ...litestar({ input: ["main.js"], types: false }),
            {
              name: "remove-lock-mid-build",
              generateBundle() {
                fs.rmdirSync(lockDir)
                throw new Error("real bundle failure")
              },
            },
          ],
        }),
      ).rejects.toThrow("real bundle failure")
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it("resets remembered user directories when the plugin instance is reused", async () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "litestar-tauri-reuse-")))
    try {
      const outDir = path.join(root, "native-dist")
      fs.writeFileSync(path.join(root, "index.html"), "<main>Native</main>")
      vi.stubEnv("LITESTAR_VITE_TAURI", JSON.stringify({ root, outDir, protectedPaths: [] }))
      const plugins = litestar({ input: ["main.js"], types: false })
      await expect(build({ configFile: false, root, logLevel: "silent", build: { outDir }, plugins })).rejects.toThrow("separate from sources and the web output")
      await build({ configFile: false, root, logLevel: "silent", plugins })
      expect(fs.readdirSync(outDir)).toEqual(["index.html"])
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })
})
