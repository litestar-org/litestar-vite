/**
 * Stale-chunk reload helper for Vite `vite:preloadError` events.
 *
 * After a new frontend deploy, browser tabs that stayed open across the rollout
 * still reference the previous hashed JS/CSS chunk names. When the user navigates
 * to a lazy route, Vite emits a cancelable `vite:preloadError` event on `window`.
 *
 * `registerPreloadErrorHandler()` tracks the failing chunk URL in `sessionStorage`
 * and reloads the page at most once per failing chunk, preventing infinite reload
 * loops when a chunk is genuinely unreachable or storage is disabled.
 *
 * @module
 */

/** Default `sessionStorage` key used to guard against reload loops. */
export const DEFAULT_PRELOAD_ERROR_STORAGE_KEY = "litestar:vite-preload-error"

/** Minimal storage interface compatible with `window.sessionStorage`. */
export interface PreloadErrorStorage {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem?(key: string): void
}

/** Configuration options for {@link registerPreloadErrorHandler}. */
export interface PreloadErrorHandlerOptions {
  /** Storage key used to remember the last chunk URL that triggered a reload. Defaults to `"litestar:vite-preload-error"`. */
  storageKey?: string
  /** Storage backend used for loop protection. Defaults to `window.sessionStorage`. Pass `null` to disable storage-backed reloads. */
  storage?: PreloadErrorStorage | null
  /** Custom reload callback. Defaults to `() => window.location.reload()`. */
  reload?: () => void
  /** Optional callback invoked immediately before triggering a reload. */
  onReload?: (chunkKey: string, event: Event) => void
  /** Optional callback invoked when a reload is skipped (repeat failure for the same chunk or unavailable storage). */
  onError?: (chunkKey: string, event: Event) => void
}

interface VitePreloadErrorEvent extends Event {
  payload?: unknown
}

const CHUNK_URL_RE = /(?:https?:\/\/[^\s"'`<>)]+|\/[^\s"'`<>)]+)/

function extractChunkKeyFromMessage(message: string): string {
  const trimmed = message.trim()
  if (!trimmed) {
    return ""
  }
  const match = CHUNK_URL_RE.exec(trimmed)
  if (match?.[0]) {
    return match[0].replace(/[.,;:!?]+$/, "")
  }
  return trimmed
}

function resolveStorage(explicit: PreloadErrorStorage | null | undefined): PreloadErrorStorage | null {
  if (explicit !== undefined) {
    return explicit
  }
  if (typeof window === "undefined") {
    return null
  }
  try {
    return window.sessionStorage ?? null
  } catch {
    return null
  }
}

/**
 * Extract a stable chunk identifier from a Vite `vite:preloadError` event.
 *
 * Reads `event.payload` (typically an `Error` whose message names the missing
 * JS module or CSS stylesheet URL) and falls back to `window.location.href` or
 * `"unknown"` when no payload is present.
 *
 * @param event - The dispatched `vite:preloadError` event.
 * @returns Normalized chunk URL or error key used for loop detection.
 */
export function getPreloadErrorChunkKey(event: Event): string {
  const payload = (event as VitePreloadErrorEvent).payload
  if (typeof payload === "string") {
    const key = extractChunkKeyFromMessage(payload)
    if (key) {
      return key
    }
  } else if (payload instanceof Error) {
    const key = extractChunkKeyFromMessage(payload.message)
    if (key) {
      return key
    }
  } else if (typeof payload === "object" && payload !== null && "message" in payload) {
    const maybeMessage = (payload as { message?: unknown }).message
    if (typeof maybeMessage === "string") {
      const key = extractChunkKeyFromMessage(maybeMessage)
      if (key) {
        return key
      }
    }
  }
  if (typeof window !== "undefined" && window.location?.href) {
    return window.location.href
  }
  return "unknown"
}

/**
 * Clear any recorded preload error chunk key from storage.
 *
 * Safe to call in SSR environments or when `sessionStorage` is restricted.
 *
 * @param storageKey - Storage key to clear. Defaults to {@link DEFAULT_PRELOAD_ERROR_STORAGE_KEY}.
 * @param storage - Optional storage implementation. Defaults to `window.sessionStorage`.
 */
export function clearPreloadErrorState(storageKey: string = DEFAULT_PRELOAD_ERROR_STORAGE_KEY, storage?: PreloadErrorStorage | null): void {
  const resolved = resolveStorage(storage)
  if (!resolved) {
    return
  }
  try {
    if (typeof resolved.removeItem === "function") {
      resolved.removeItem(storageKey)
    } else {
      resolved.setItem(storageKey, "")
    }
  } catch {
    // Ignore storage access errors in restricted browser contexts.
  }
}

/**
 * Register a `vite:preloadError` listener that reloads once per missing chunk.
 *
 * When a lazy chunk fails to load after a deploy, the handler records the
 * failing chunk key in `sessionStorage`, cancels the default error via
 * `event.preventDefault()`, and triggers `window.location.reload()`. If the
 * same chunk fails again after reloading, or if `sessionStorage` cannot be read
 * or written, the handler skips the reload so the tab never loops.
 *
 * Safe to call during SSR (returns a no-op cleanup function when `window` is
 * undefined).
 *
 * @param options - Optional storage, reload, and lifecycle callbacks.
 * @returns Cleanup function that unregisters the `vite:preloadError` listener.
 *
 * @example
 * ```ts
 * import { registerPreloadErrorHandler } from "litestar-vite-plugin/helpers"
 *
 * registerPreloadErrorHandler()
 * ```
 */
export function registerPreloadErrorHandler(options: PreloadErrorHandlerOptions = {}): () => void {
  if (typeof window === "undefined" || typeof window.addEventListener !== "function") {
    return () => {}
  }

  const storageKey = options.storageKey ?? DEFAULT_PRELOAD_ERROR_STORAGE_KEY
  const reload =
    options.reload ??
    (() => {
      window.location.reload()
    })

  const listener: EventListener = (event: Event) => {
    const chunkKey = getPreloadErrorChunkKey(event)
    const storage = resolveStorage(options.storage)
    if (!storage) {
      options.onError?.(chunkKey, event)
      return
    }

    let previousChunkKey: string | null
    try {
      previousChunkKey = storage.getItem(storageKey)
    } catch {
      options.onError?.(chunkKey, event)
      return
    }

    if (previousChunkKey === chunkKey) {
      options.onError?.(chunkKey, event)
      return
    }

    try {
      storage.setItem(storageKey, chunkKey)
    } catch {
      options.onError?.(chunkKey, event)
      return
    }

    event.preventDefault()
    options.onReload?.(chunkKey, event)
    reload()
  }

  window.addEventListener("vite:preloadError", listener)
  return () => {
    window.removeEventListener("vite:preloadError", listener)
  }
}
