import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { clearPreloadErrorState, DEFAULT_PRELOAD_ERROR_STORAGE_KEY, getPreloadErrorChunkKey, type PreloadErrorStorage, registerPreloadErrorHandler } from "../../src/helpers/index"

function createPreloadErrorEvent(payload?: unknown): Event {
  const event = new Event("vite:preloadError", { cancelable: true }) as Event & { payload?: unknown }
  if (payload !== undefined) {
    event.payload = payload
  }
  return event
}

function createMemoryStorage(): PreloadErrorStorage & { store: Map<string, string> } {
  const store = new Map<string, string>()
  return {
    store,
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => {
      store.set(key, value)
    },
    removeItem: (key: string) => {
      store.delete(key)
    },
  }
}

describe("preload error helper", () => {
  beforeEach(() => {
    window.sessionStorage.clear()
  })

  afterEach(() => {
    window.sessionStorage.clear()
    vi.restoreAllMocks()
  })

  describe("getPreloadErrorChunkKey", () => {
    it("extracts full URLs from dynamic import Error payloads", () => {
      const event = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: https://app.example.com/static/assets/Dashboard-a1b2c3.js"))

      expect(getPreloadErrorChunkKey(event)).toBe("https://app.example.com/static/assets/Dashboard-a1b2c3.js")
    })

    it("extracts relative asset paths from CSS preload Error payloads", () => {
      const event = createPreloadErrorEvent(new Error("Unable to preload CSS for /static/assets/app-deadbeef.css."))

      expect(getPreloadErrorChunkKey(event)).toBe("/static/assets/app-deadbeef.css")
    })

    it("handles string payloads and message objects", () => {
      expect(getPreloadErrorChunkKey(createPreloadErrorEvent("Failed loading /assets/chunk.js"))).toBe("/assets/chunk.js")
      expect(getPreloadErrorChunkKey(createPreloadErrorEvent({ message: "chunk load failed" }))).toBe("chunk load failed")
    })

    it("falls back to window.location.href when payload is absent or empty", () => {
      expect(getPreloadErrorChunkKey(createPreloadErrorEvent())).toBe(window.location.href)
      expect(getPreloadErrorChunkKey(createPreloadErrorEvent("   "))).toBe(window.location.href)
    })
  })

  describe("registerPreloadErrorHandler", () => {
    it("reloads once for a stale chunk and skips repeat reloads for the same chunk", () => {
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const onReload = vi.fn()
      const onError = vi.fn()
      const unregister = registerPreloadErrorHandler({ storage, reload, onReload, onError })

      try {
        const firstEvent = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: https://app.example.com/static/assets/Home-v1.js"))
        window.dispatchEvent(firstEvent)

        expect(firstEvent.defaultPrevented).toBe(true)
        expect(reload).toHaveBeenCalledTimes(1)
        expect(onReload).toHaveBeenCalledWith("https://app.example.com/static/assets/Home-v1.js", firstEvent)
        expect(onError).not.toHaveBeenCalled()
        expect(storage.getItem(DEFAULT_PRELOAD_ERROR_STORAGE_KEY)).toBe("https://app.example.com/static/assets/Home-v1.js")

        const secondEvent = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: https://app.example.com/static/assets/Home-v1.js"))
        window.dispatchEvent(secondEvent)

        expect(secondEvent.defaultPrevented).toBe(false)
        expect(reload).toHaveBeenCalledTimes(1)
        expect(onError).toHaveBeenCalledWith("https://app.example.com/static/assets/Home-v1.js", secondEvent)
      } finally {
        unregister()
      }
    })

    it("reloads again when a subsequent deploy produces a different missing chunk URL", () => {
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const unregister = registerPreloadErrorHandler({ storage, reload })

      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/Home-v1.js")))
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/Home-v2.js")))

        expect(reload).toHaveBeenCalledTimes(2)
        expect(storage.getItem(DEFAULT_PRELOAD_ERROR_STORAGE_KEY)).toBe("/assets/Home-v2.js")
      } finally {
        unregister()
      }
    })

    it("uses window.sessionStorage and a custom storage key by default", () => {
      const reload = vi.fn()
      const unregister = registerPreloadErrorHandler({ storageKey: "custom:preload", reload })

      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Unable to preload CSS for /assets/style-v1.css")))

        expect(reload).toHaveBeenCalledTimes(1)
        expect(window.sessionStorage.getItem("custom:preload")).toBe("/assets/style-v1.css")
      } finally {
        unregister()
      }
    })

    it("never reloads when storage is null or throws SecurityError", () => {
      const reload = vi.fn()
      const onError = vi.fn()
      const brokenStorage: PreloadErrorStorage = {
        getItem: () => {
          throw new Error("SecurityError")
        },
        setItem: () => {
          throw new Error("QuotaExceededError")
        },
      }

      const unregisterBroken = registerPreloadErrorHandler({ storage: brokenStorage, reload, onError })
      const unregisterNull = registerPreloadErrorHandler({ storage: null, reload, onError })

      try {
        const event = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/broken.js"))
        window.dispatchEvent(event)

        expect(event.defaultPrevented).toBe(false)
        expect(reload).not.toHaveBeenCalled()
        expect(onError).toHaveBeenCalledTimes(2)
      } finally {
        unregisterBroken()
        unregisterNull()
      }
    })

    it("skips reload when setItem throws after a successful getItem", () => {
      const reload = vi.fn()
      const onError = vi.fn()
      const writeFailingStorage: PreloadErrorStorage = {
        getItem: () => null,
        setItem: () => {
          throw new Error("QuotaExceededError")
        },
      }

      const unregister = registerPreloadErrorHandler({ storage: writeFailingStorage, reload, onError })
      try {
        const event = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/quota.js"))
        window.dispatchEvent(event)

        expect(event.defaultPrevented).toBe(false)
        expect(reload).not.toHaveBeenCalled()
        expect(onError).toHaveBeenCalledWith("/assets/quota.js", event)
      } finally {
        unregister()
      }
    })

    it("unregisters its window listener when cleanup is called", () => {
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const unregister = registerPreloadErrorHandler({ storage, reload })
      unregister()

      window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/after.js")))
      expect(reload).not.toHaveBeenCalled()
    })

    it("returns a safe no-op during SSR when window is undefined", () => {
      const originalWindow = globalThis.window
      vi.stubGlobal("window", undefined)

      try {
        const unregister = registerPreloadErrorHandler()
        expect(() => unregister()).not.toThrow()
        expect(getPreloadErrorChunkKey(new Event("vite:preloadError"))).toBe("unknown")
        expect(() => clearPreloadErrorState()).not.toThrow()
      } finally {
        vi.stubGlobal("window", originalWindow)
      }
    })
  })

  describe("clearPreloadErrorState", () => {
    it("clears recorded chunk state with removeItem or fallback setItem", () => {
      const storage = createMemoryStorage()
      storage.setItem(DEFAULT_PRELOAD_ERROR_STORAGE_KEY, "/assets/old.js")

      clearPreloadErrorState(DEFAULT_PRELOAD_ERROR_STORAGE_KEY, storage)
      expect(storage.getItem(DEFAULT_PRELOAD_ERROR_STORAGE_KEY)).toBeNull()

      const setItem = vi.fn()
      clearPreloadErrorState("custom:key", { getItem: () => "old", setItem })
      expect(setItem).toHaveBeenCalledWith("custom:key", "")
    })
  })
})
