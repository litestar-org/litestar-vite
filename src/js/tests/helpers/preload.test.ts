import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  clearPreloadErrorState,
  DEFAULT_PRELOAD_ERROR_COOLDOWN_MS,
  DEFAULT_PRELOAD_ERROR_STORAGE_KEY,
  getPreloadErrorChunkKey,
  type PreloadErrorStorage,
  registerPreloadErrorHandler,
} from "../../src/helpers/index"

interface ParsedPreloadState {
  v: number
  c: [string, number][]
  o?: number
}

function readStoredState(storage: PreloadErrorStorage, key = DEFAULT_PRELOAD_ERROR_STORAGE_KEY): ParsedPreloadState {
  const raw = storage.getItem(key)
  expect(raw).not.toBeNull()
  return JSON.parse(raw as string) as ParsedPreloadState
}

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
    vi.useRealTimers()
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
    it("reloads once for a stale chunk and skips repeat reloads after reload within the cooldown window", () => {
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const onReload = vi.fn()
      const onError = vi.fn()

      const unregisterFirst = registerPreloadErrorHandler({ storage, reload, onReload, onError })
      try {
        const firstEvent = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: https://app.example.com/static/assets/Home-v1.js"))
        window.dispatchEvent(firstEvent)

        expect(firstEvent.defaultPrevented).toBe(true)
        expect(reload).toHaveBeenCalledTimes(1)
        expect(onReload).toHaveBeenCalledWith("https://app.example.com/static/assets/Home-v1.js", firstEvent)
        expect(onError).not.toHaveBeenCalled()
        expect(readStoredState(storage).c.map(([key]) => key)).toEqual(["https://app.example.com/static/assets/Home-v1.js"])
      } finally {
        unregisterFirst()
      }

      const unregisterSecond = registerPreloadErrorHandler({ storage, reload, onReload, onError })
      try {
        const secondEvent = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: https://app.example.com/static/assets/Home-v1.js"))
        window.dispatchEvent(secondEvent)

        expect(secondEvent.defaultPrevented).toBe(false)
        expect(reload).toHaveBeenCalledTimes(1)
        expect(onError).toHaveBeenCalledWith("https://app.example.com/static/assets/Home-v1.js", secondEvent)
      } finally {
        unregisterSecond()
      }
    })

    it("reloads again on the next page load when a subsequent deploy produces a different missing chunk URL", () => {
      const storage = createMemoryStorage()
      const reload = vi.fn()

      const unregisterFirst = registerPreloadErrorHandler({ storage, reload })
      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/Home-v1.js")))
      } finally {
        unregisterFirst()
      }

      const unregisterSecond = registerPreloadErrorHandler({ storage, reload })
      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/Home-v2.js")))
      } finally {
        unregisterSecond()
      }

      expect(reload).toHaveBeenCalledTimes(2)
      expect(readStoredState(storage).c.map(([key]) => key)).toEqual(["/assets/Home-v1.js", "/assets/Home-v2.js"])
    })

    it("reloads once per page load and does not loop when multiple distinct chunks persistently fail", () => {
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const onReload = vi.fn()
      const onError = vi.fn()

      const unregisterFirst = registerPreloadErrorHandler({ storage, reload, onReload, onError })
      try {
        const cssA = createPreloadErrorEvent(new Error("Unable to preload CSS for https://app.example.com/assets/a.css"))
        const cssB = createPreloadErrorEvent(new Error("Unable to preload CSS for https://app.example.com/assets/b.css"))
        const jsC = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: https://app.example.com/assets/c.js"))
        const duplicateCssA = createPreloadErrorEvent(new Error("Unable to preload CSS for https://app.example.com/assets/a.css"))

        window.dispatchEvent(cssA)
        window.dispatchEvent(cssB)
        window.dispatchEvent(jsC)
        window.dispatchEvent(duplicateCssA)

        expect(cssA.defaultPrevented).toBe(true)
        expect(cssB.defaultPrevented).toBe(true)
        expect(jsC.defaultPrevented).toBe(true)
        expect(duplicateCssA.defaultPrevented).toBe(true)
        expect(reload).toHaveBeenCalledTimes(1)
        expect(onReload).toHaveBeenCalledTimes(1)
        expect(onReload).toHaveBeenCalledWith("https://app.example.com/assets/a.css", cssA)
        expect(onError).not.toHaveBeenCalled()
      } finally {
        unregisterFirst()
      }

      const unregisterSecond = registerPreloadErrorHandler({ storage, reload, onReload, onError })
      try {
        const cssA = createPreloadErrorEvent(new Error("Unable to preload CSS for https://app.example.com/assets/a.css"))
        const cssB = createPreloadErrorEvent(new Error("Unable to preload CSS for https://app.example.com/assets/b.css"))
        const jsC = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: https://app.example.com/assets/c.js"))

        window.dispatchEvent(cssA)
        window.dispatchEvent(cssB)
        window.dispatchEvent(jsC)

        expect(cssA.defaultPrevented).toBe(false)
        expect(cssB.defaultPrevented).toBe(false)
        expect(jsC.defaultPrevented).toBe(false)
        expect(reload).toHaveBeenCalledTimes(1)
        expect(onError).toHaveBeenCalledTimes(3)
      } finally {
        unregisterSecond()
      }
    })

    it("stops without oscillating when independent failing chunks unload on separate reloads", () => {
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const onError = vi.fn()

      const first = registerPreloadErrorHandler({ storage, reload, onError })
      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/a.js")))
      } finally {
        first()
      }

      const second = registerPreloadErrorHandler({ storage, reload, onError })
      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/a.js")))
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/b.js")))
      } finally {
        second()
      }

      const third = registerPreloadErrorHandler({ storage, reload, onError })
      try {
        const eventA = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/a.js"))
        const eventB = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/b.js"))
        window.dispatchEvent(eventA)
        window.dispatchEvent(eventB)
        expect(eventA.defaultPrevented).toBe(false)
        expect(eventB.defaultPrevented).toBe(false)
      } finally {
        third()
      }

      expect(reload).toHaveBeenCalledTimes(2)
      expect(onError).toHaveBeenCalledTimes(3)
    })

    it("ignores events already canceled with event.preventDefault()", () => {
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const onError = vi.fn()
      const customListener: EventListener = (event) => {
        event.preventDefault()
      }

      window.addEventListener("vite:preloadError", customListener)
      const unregister = registerPreloadErrorHandler({ storage, reload, onError })
      try {
        const event = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/custom.js"))
        window.dispatchEvent(event)

        expect(reload).not.toHaveBeenCalled()
        expect(onError).not.toHaveBeenCalled()
        expect(storage.getItem(DEFAULT_PRELOAD_ERROR_STORAGE_KEY)).toBeNull()
      } finally {
        unregister()
        window.removeEventListener("vite:preloadError", customListener)
      }
    })

    it("does not trigger spurious onError on a second listener sharing storage during the first reload", () => {
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const secondaryReload = vi.fn()
      const secondaryError = vi.fn()

      const unregisterPrimary = registerPreloadErrorHandler({ storage, reload })
      const unregisterSecondary = registerPreloadErrorHandler({ storage, reload: secondaryReload, onError: secondaryError })
      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/dup.js")))
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/dup-2.js")))

        expect(reload).toHaveBeenCalledTimes(1)
        expect(secondaryReload).not.toHaveBeenCalled()
        expect(secondaryError).not.toHaveBeenCalled()
      } finally {
        unregisterPrimary()
        unregisterSecondary()
      }

      const unregisterAfterReload = registerPreloadErrorHandler({ storage, reload: secondaryReload, onError: secondaryError })
      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/dup.js")))
        expect(secondaryReload).not.toHaveBeenCalled()
        expect(secondaryError).toHaveBeenCalledTimes(1)
      } finally {
        unregisterAfterReload()
      }
    })

    it("allows URL-less errors and empty payloads to reload again after cooldownMs expires", () => {
      vi.useFakeTimers()
      vi.setSystemTime(new Date("2026-12-28T00:00:00Z"))
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const onError = vi.fn()

      const dispatchOnFreshLoad = (payload?: unknown): void => {
        const unregister = registerPreloadErrorHandler({ storage, reload, onError })
        try {
          window.dispatchEvent(createPreloadErrorEvent(payload))
        } finally {
          unregister()
        }
      }

      dispatchOnFreshLoad(new TypeError("Importing a module script failed."))
      dispatchOnFreshLoad()
      expect(reload).toHaveBeenCalledTimes(2)

      vi.advanceTimersByTime(DEFAULT_PRELOAD_ERROR_COOLDOWN_MS - 1)
      dispatchOnFreshLoad(new TypeError("Importing a module script failed."))
      dispatchOnFreshLoad()
      expect(reload).toHaveBeenCalledTimes(2)
      expect(onError).toHaveBeenCalledTimes(2)

      vi.advanceTimersByTime(1)
      dispatchOnFreshLoad(new TypeError("Importing a module script failed."))
      dispatchOnFreshLoad()
      expect(reload).toHaveBeenCalledTimes(4)
    })

    it("supports Infinity cooldown and falls back to the default for non-positive or NaN cooldownMs", () => {
      vi.useFakeTimers()
      vi.setSystemTime(new Date("2026-12-28T00:00:00Z"))

      const infiniteStorage = createMemoryStorage()
      const infiniteReload = vi.fn()
      const firstInf = registerPreloadErrorHandler({ storage: infiniteStorage, reload: infiniteReload, cooldownMs: Number.POSITIVE_INFINITY })
      window.dispatchEvent(createPreloadErrorEvent(new TypeError("Importing a module script failed.")))
      firstInf()

      vi.advanceTimersByTime(24 * 60 * 60 * 1000)
      const secondInf = registerPreloadErrorHandler({ storage: infiniteStorage, reload: infiniteReload, cooldownMs: Number.POSITIVE_INFINITY })
      window.dispatchEvent(createPreloadErrorEvent(new TypeError("Importing a module script failed.")))
      secondInf()
      expect(infiniteReload).toHaveBeenCalledTimes(1)

      for (const invalid of [0, -100, Number.NEGATIVE_INFINITY, Number.NaN]) {
        const storage = createMemoryStorage()
        const reload = vi.fn()
        const u1 = registerPreloadErrorHandler({ storage, reload, cooldownMs: invalid })
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/invalid-cd.js")))
        u1()

        vi.advanceTimersByTime(DEFAULT_PRELOAD_ERROR_COOLDOWN_MS - 1)
        const u2 = registerPreloadErrorHandler({ storage, reload, cooldownMs: invalid })
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/invalid-cd.js")))
        u2()
        expect(reload).toHaveBeenCalledTimes(1)

        vi.advanceTimersByTime(1)
        const u3 = registerPreloadErrorHandler({ storage, reload, cooldownMs: invalid })
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/invalid-cd.js")))
        u3()
        expect(reload).toHaveBeenCalledTimes(2)
      }
    })

    it("honors and migrates legacy single-string storage entries so they expire after cooldownMs", () => {
      vi.useFakeTimers()
      vi.setSystemTime(new Date("2026-12-28T00:00:00Z"))
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const onError = vi.fn()
      storage.setItem(DEFAULT_PRELOAD_ERROR_STORAGE_KEY, "Importing a module script failed.")

      const first = registerPreloadErrorHandler({ storage, reload, onError })
      window.dispatchEvent(createPreloadErrorEvent(new TypeError("Importing a module script failed.")))
      first()

      expect(reload).not.toHaveBeenCalled()
      expect(onError).toHaveBeenCalledTimes(1)
      expect(readStoredState(storage).v).toBe(1)

      vi.advanceTimersByTime(DEFAULT_PRELOAD_ERROR_COOLDOWN_MS)
      const second = registerPreloadErrorHandler({ storage, reload, onError })
      window.dispatchEvent(createPreloadErrorEvent(new TypeError("Importing a module script failed.")))
      second()

      expect(reload).toHaveBeenCalledTimes(1)
    })

    it("pauses reloads across the cooldown window when active tracked chunks overflow the cap", () => {
      vi.useFakeTimers()
      vi.setSystemTime(new Date("2026-12-28T00:00:00Z"))
      const storage = createMemoryStorage()
      const reload = vi.fn()
      const onError = vi.fn()

      const first = registerPreloadErrorHandler({ storage, reload, onError })
      try {
        for (let i = 0; i < 70; i += 1) {
          window.dispatchEvent(createPreloadErrorEvent(new Error(`Failed to fetch dynamically imported module: /assets/chunk-${i}.js`)))
        }
      } finally {
        first()
      }

      const stored = readStoredState(storage)
      expect(reload).toHaveBeenCalledTimes(1)
      expect(stored.c).toHaveLength(64)
      expect(stored.o).toBe(Date.now())

      const second = registerPreloadErrorHandler({ storage, reload, onError })
      try {
        const evictedEvent = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/chunk-0.js"))
        window.dispatchEvent(evictedEvent)
        expect(evictedEvent.defaultPrevented).toBe(false)
        expect(reload).toHaveBeenCalledTimes(1)
        expect(onError).toHaveBeenCalledTimes(1)
      } finally {
        second()
      }

      vi.advanceTimersByTime(DEFAULT_PRELOAD_ERROR_COOLDOWN_MS)
      const third = registerPreloadErrorHandler({ storage, reload, onError })
      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/chunk-0.js")))
        expect(reload).toHaveBeenCalledTimes(2)
      } finally {
        third()
      }
    })

    it("handles corrupt storage payloads, duplicate keys, __proto__, and backward clock skew safely", () => {
      vi.useFakeTimers()
      vi.setSystemTime(new Date("2026-12-28T00:00:00Z"))

      for (const raw of ["", "{broken", "[broken", "{}", "[]", '{"v":99,"c":[]}', '{"v":1,"c":"bad"}']) {
        const storage = createMemoryStorage()
        const reload = vi.fn()
        storage.setItem(DEFAULT_PRELOAD_ERROR_STORAGE_KEY, raw)
        const unregister = registerPreloadErrorHandler({ storage, reload })
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/ok.js")))
        unregister()
        expect(reload).toHaveBeenCalledTimes(1)
      }

      const protoStorage = createMemoryStorage()
      const protoReload = vi.fn()
      const now = Date.now()
      protoStorage.setItem(
        DEFAULT_PRELOAD_ERROR_STORAGE_KEY,
        JSON.stringify({
          v: 1,
          c: [
            ["bad"],
            ["", now],
            ["__proto__", now],
            ["/assets/future.js", now + DEFAULT_PRELOAD_ERROR_COOLDOWN_MS + 1000],
            ["/assets/dup.js", now - 20_000],
            ["/assets/dup.js", now - 1000],
            ["/assets/dup-rev.js", now - 1000],
            ["/assets/dup-rev.js", now - 20_000],
          ],
        }),
      )

      const unregisterProto = registerPreloadErrorHandler({ storage: protoStorage, reload: protoReload })
      try {
        window.dispatchEvent(createPreloadErrorEvent("__proto__"))
        expect(protoReload).not.toHaveBeenCalled()
        expect(Object.keys(Object.prototype)).toEqual([])

        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/future.js")))
        expect(protoReload).toHaveBeenCalledTimes(1)

        const persisted = readStoredState(protoStorage).c
        expect(persisted.filter(([key]) => key === "/assets/dup.js")).toEqual([["/assets/dup.js", now - 1000]])
        expect(persisted.filter(([key]) => key === "/assets/dup-rev.js")).toEqual([["/assets/dup-rev.js", now - 1000]])
        expect(persisted.filter(([key]) => key === "__proto__")).toEqual([["__proto__", now]])
      } finally {
        unregisterProto()
      }

      vi.advanceTimersByTime(15_000)
      const unregisterAfterAdvance = registerPreloadErrorHandler({ storage: protoStorage, reload: protoReload })
      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/dup.js")))
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/dup-rev.js")))
        expect(protoReload).toHaveBeenCalledTimes(1)
      } finally {
        unregisterAfterAdvance()
      }
    })

    it("parses and sorts stored entries chronologically without calling Array.prototype.toSorted", () => {
      vi.useFakeTimers()
      vi.setSystemTime(new Date("2026-12-28T00:00:00Z"))
      const now = Date.now()
      const storage = createMemoryStorage()
      storage.setItem(
        DEFAULT_PRELOAD_ERROR_STORAGE_KEY,
        JSON.stringify({
          v: 1,
          c: [
            ["/assets/later.js", now - 1000],
            ["/assets/earlier.js", now - 5000],
          ],
        }),
      )
      const reload = vi.fn()
      const toSortedSpy = vi.spyOn(Array.prototype, "toSorted").mockImplementation(() => {
        throw new TypeError("toSorted is not supported")
      })

      const unregister = registerPreloadErrorHandler({ storage, reload })
      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/newest.js")))
        expect(reload).toHaveBeenCalledTimes(1)
        expect(toSortedSpy).not.toHaveBeenCalled()
        expect(readStoredState(storage).c).toEqual([
          ["/assets/earlier.js", now - 5000],
          ["/assets/later.js", now - 1000],
          ["/assets/newest.js", now],
        ])
      } finally {
        unregister()
      }
    })

    it("leaves events uncanceled and resets the in-flight guard when onReload or reload throws", () => {
      const storage = createMemoryStorage()
      const throwingReload = vi.fn(() => {
        throw new Error("reload failed")
      })
      const unregisterThrow = registerPreloadErrorHandler({ storage, reload: throwingReload })
      try {
        const firstEvent = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/a.js"))
        expect(() => window.dispatchEvent(firstEvent)).toThrow("reload failed")
        expect(firstEvent.defaultPrevented).toBe(false)
        expect(throwingReload).toHaveBeenCalledTimes(1)

        const repeatEvent = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/a.js"))
        window.dispatchEvent(repeatEvent)
        expect(repeatEvent.defaultPrevented).toBe(false)
        expect(throwingReload).toHaveBeenCalledTimes(1)

        const nextEvent = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/b.js"))
        expect(() => window.dispatchEvent(nextEvent)).toThrow("reload failed")
        expect(nextEvent.defaultPrevented).toBe(false)
        expect(throwingReload).toHaveBeenCalledTimes(2)
      } finally {
        unregisterThrow()
      }

      const hookStorage = createMemoryStorage()
      const hookReload = vi.fn()
      let shouldThrow = true
      const unregisterHook = registerPreloadErrorHandler({
        storage: hookStorage,
        reload: hookReload,
        onReload: () => {
          if (shouldThrow) {
            shouldThrow = false
            throw new Error("hook failed")
          }
        },
      })
      try {
        const failedHookEvent = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/c.js"))
        expect(() => window.dispatchEvent(failedHookEvent)).toThrow("hook failed")
        expect(failedHookEvent.defaultPrevented).toBe(false)
        expect(hookReload).not.toHaveBeenCalled()

        const okEvent = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/d.js"))
        window.dispatchEvent(okEvent)
        expect(okEvent.defaultPrevented).toBe(true)
        expect(hookReload).toHaveBeenCalledTimes(1)
      } finally {
        unregisterHook()
      }

      const flakyStorage = createMemoryStorage()
      let writes = 0
      const originalSetItem = flakyStorage.setItem
      flakyStorage.setItem = (key: string, value: string) => {
        writes += 1
        if (writes === 2) {
          throw new Error("QuotaExceededError")
        }
        originalSetItem(key, value)
      }
      const reload = vi.fn()
      const onError = vi.fn()
      const unregisterFlaky = registerPreloadErrorHandler({ storage: flakyStorage, reload, onError })
      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/first.js")))
        const second = createPreloadErrorEvent(new Error("Failed to fetch dynamically imported module: /assets/second.js"))
        window.dispatchEvent(second)

        expect(second.defaultPrevented).toBe(true)
        expect(reload).toHaveBeenCalledTimes(1)
        expect(onError).not.toHaveBeenCalled()
      } finally {
        unregisterFlaky()
      }
    })

    it("uses window.sessionStorage and a custom storage key by default", () => {
      const reload = vi.fn()
      const unregister = registerPreloadErrorHandler({ storageKey: "custom:preload", reload })

      try {
        window.dispatchEvent(createPreloadErrorEvent(new Error("Unable to preload CSS for /assets/style-v1.css")))

        expect(reload).toHaveBeenCalledTimes(1)
        expect(readStoredState(window.sessionStorage, "custom:preload").c.map(([key]) => key)).toEqual(["/assets/style-v1.css"])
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
