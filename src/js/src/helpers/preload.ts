/**
 * Stale-chunk reload helper for Vite `vite:preloadError` events.
 *
 * After a new frontend deploy, browser tabs that stayed open across the rollout
 * still reference the previous hashed JS/CSS chunk names. When the user navigates
 * to a lazy route, Vite emits a cancelable `vite:preloadError` event on `window`.
 *
 * `registerPreloadErrorHandler()` tracks attempted failing chunk keys with
 * timestamps in `sessionStorage` and reloads the page at most once per page
 * load and at most once per failing chunk within the cooldown window. This
 * prevents infinite reload loops when one or more chunks are persistently
 * unreachable or storage is unavailable, while still recovering on later
 * deploys (including in browsers whose dynamic import errors omit the chunk
 * URL, once the cooldown window elapses).
 *
 * @module
 */

/** Default `sessionStorage` key used to guard against reload loops. */
export const DEFAULT_PRELOAD_ERROR_STORAGE_KEY = "litestar:vite-preload-error"

/** Default cooldown window in milliseconds before a recorded chunk key may trigger another reload. */
export const DEFAULT_PRELOAD_ERROR_COOLDOWN_MS = 30_000

const STATE_VERSION = 1
const MAX_TRACKED_CHUNKS = 64

/** Minimal storage interface compatible with `window.sessionStorage`. */
export interface PreloadErrorStorage {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem?(key: string): void
}

/** Configuration options for {@link registerPreloadErrorHandler}. */
export interface PreloadErrorHandlerOptions {
  /**
   * Storage key used to remember failing chunk keys that triggered a reload.
   *
   * @default "litestar:vite-preload-error"
   */
  storageKey?: string
  /**
   * Storage backend used for loop protection. Pass `null` to disable storage-backed reloads.
   *
   * @default window.sessionStorage
   */
  storage?: PreloadErrorStorage | null
  /**
   * Cooldown window in milliseconds before retrying a reload for the same failing chunk key, or for any chunk after the bounded tracked-chunk cache overflows. Pass `Infinity` to keep suppression for the rest of the browser session. Non-positive or `NaN` values fall back to the default.
   *
   * @default 30000
   */
  cooldownMs?: number
  /** Custom reload callback. Defaults to `() => window.location.reload()`. */
  reload?: () => void
  /** Optional callback invoked immediately before triggering a reload. */
  onReload?: (chunkKey: string, event: Event) => void
  /** Optional callback invoked when a reload is skipped (repeat failure within the cooldown window, cache overflow pause, or unavailable storage). */
  onError?: (chunkKey: string, event: Event) => void
}

interface VitePreloadErrorEvent extends Event {
  payload?: unknown
}

interface StoredPreloadErrorState {
  chunks: Map<string, number>
  overflowedAt: number | null
  needsPersist: boolean
}

interface SerializedPreloadErrorState {
  v: number
  c: [string, number][]
  o?: number
}

const CHUNK_URL_RE = /(?:https?:\/\/[^\s"'`<>)]+|\/[^\s"'`<>)]+)/

function normalizeCooldownMs(value: number | undefined): number {
  if (value === undefined || Number.isNaN(value) || value <= 0) {
    return DEFAULT_PRELOAD_ERROR_COOLDOWN_MS
  }
  return value
}

function isWithinCooldown(recordedAt: number, now: number, cooldownMs: number): boolean {
  if (cooldownMs === Number.POSITIVE_INFINITY) {
    return true
  }
  return Math.abs(now - recordedAt) < cooldownMs
}

function sortEntriesByTimestamp(entries: Iterable<[string, number]>): [string, number][] {
  const sorted: [string, number][] = []
  for (const entry of entries) {
    let index = sorted.length
    while (index > 0 && sorted[index - 1][1] > entry[1]) {
      sorted[index] = sorted[index - 1]
      index -= 1
    }
    sorted[index] = entry
  }
  return sorted
}

function emptyStoredState(): StoredPreloadErrorState {
  return { chunks: new Map(), overflowedAt: null, needsPersist: false }
}

function parseStoredState(raw: string | null, now: number, cooldownMs: number): StoredPreloadErrorState {
  if (raw === null || raw === "") {
    return emptyStoredState()
  }

  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    if (raw.startsWith("{") || raw.startsWith("[")) {
      return emptyStoredState()
    }
    return { chunks: new Map([[raw, now]]), overflowedAt: null, needsPersist: true }
  }

  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return emptyStoredState()
  }

  const record = parsed as Partial<SerializedPreloadErrorState>
  if (record.v !== STATE_VERSION || !Array.isArray(record.c)) {
    return emptyStoredState()
  }

  const deduped = new Map<string, number>()
  for (const entry of record.c) {
    if (!Array.isArray(entry) || entry.length < 2) {
      continue
    }
    const [key, recordedAt] = entry
    if (typeof key !== "string" || key.length === 0 || typeof recordedAt !== "number" || !Number.isFinite(recordedAt)) {
      continue
    }
    if (!isWithinCooldown(recordedAt, now, cooldownMs)) {
      continue
    }
    const existing = deduped.get(key)
    if (existing === undefined || recordedAt > existing) {
      deduped.set(key, recordedAt)
    }
  }

  const sorted = sortEntriesByTimestamp(deduped.entries())
  let overflowedAt = typeof record.o === "number" && Number.isFinite(record.o) && isWithinCooldown(record.o, now, cooldownMs) ? record.o : null
  if (sorted.length > MAX_TRACKED_CHUNKS) {
    sorted.splice(0, sorted.length - MAX_TRACKED_CHUNKS)
    overflowedAt ??= now
  }

  return { chunks: new Map(sorted), overflowedAt, needsPersist: false }
}

function serializeStoredState(state: StoredPreloadErrorState): string {
  const payload: SerializedPreloadErrorState = {
    v: STATE_VERSION,
    c: [...state.chunks.entries()],
  }
  if (state.overflowedAt !== null) {
    payload.o = state.overflowedAt
  }
  return JSON.stringify(payload)
}

function isSuppressed(state: StoredPreloadErrorState, chunkKey: string, now: number, cooldownMs: number): boolean {
  const recordedAt = state.chunks.get(chunkKey)
  if (recordedAt !== undefined && isWithinCooldown(recordedAt, now, cooldownMs)) {
    return true
  }
  return state.overflowedAt !== null && isWithinCooldown(state.overflowedAt, now, cooldownMs)
}

function recordChunkKey(state: StoredPreloadErrorState, chunkKey: string, now: number): boolean {
  if (state.chunks.has(chunkKey)) {
    return false
  }
  if (state.chunks.size >= MAX_TRACKED_CHUNKS) {
    const oldestKey = state.chunks.keys().next().value
    if (oldestKey !== undefined) {
      state.chunks.delete(oldestKey)
      state.overflowedAt = now
    }
  }
  state.chunks.set(chunkKey, now)
  return true
}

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
 * Clear any recorded preload error state from storage.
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
 * Register a `vite:preloadError` listener that reloads once per missing chunk within a cooldown window.
 *
 * When a lazy chunk fails to load after a deploy, the handler records the
 * failing chunk key with a timestamp in `sessionStorage`, triggers
 * `window.location.reload()` at most once for the current page load, and
 * cancels the default error via `event.preventDefault()` (leaving the event
 * uncanceled if `onReload` or `reload` throws). Additional failures fired
 * before the reload completes are also recorded and prevented so a reload with
 * multiple missing chunks does not loop.
 *
 * Events already canceled by an earlier listener (`event.defaultPrevented`) are
 * ignored. If the same chunk fails again within `cooldownMs`, the tracked-chunk
 * cache overflowed within `cooldownMs`, or `sessionStorage` cannot be read or
 * written, the handler skips the reload and calls `onError` instead.
 *
 * Safe to call during SSR (returns a no-op cleanup function when `window` is
 * undefined).
 *
 * @param options - Optional storage, cooldown, reload, and lifecycle callbacks.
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
  const cooldownMs = normalizeCooldownMs(options.cooldownMs)
  const reload =
    options.reload ??
    (() => {
      window.location.reload()
    })
  let reloadScheduled = false

  const listener: EventListener = (event: Event) => {
    if (event.defaultPrevented) {
      return
    }

    const chunkKey = getPreloadErrorChunkKey(event)
    const storage = resolveStorage(options.storage)
    const now = Date.now()

    if (reloadScheduled) {
      if (storage) {
        try {
          const state = parseStoredState(storage.getItem(storageKey), now, cooldownMs)
          if (recordChunkKey(state, chunkKey, now) || state.needsPersist) {
            storage.setItem(storageKey, serializeStoredState(state))
          }
        } catch {
          // A reload is already in flight; ignore secondary persistence failures.
        }
      }
      event.preventDefault()
      return
    }

    if (!storage) {
      options.onError?.(chunkKey, event)
      return
    }

    let state: StoredPreloadErrorState
    try {
      state = parseStoredState(storage.getItem(storageKey), now, cooldownMs)
    } catch {
      options.onError?.(chunkKey, event)
      return
    }

    if (isSuppressed(state, chunkKey, now, cooldownMs)) {
      if (state.needsPersist) {
        try {
          storage.setItem(storageKey, serializeStoredState(state))
        } catch {
          // Best-effort migration of legacy un-timestamped entries.
        }
      }
      options.onError?.(chunkKey, event)
      return
    }

    recordChunkKey(state, chunkKey, now)
    try {
      storage.setItem(storageKey, serializeStoredState(state))
    } catch {
      options.onError?.(chunkKey, event)
      return
    }

    reloadScheduled = true
    try {
      options.onReload?.(chunkKey, event)
      reload()
      event.preventDefault()
    } catch (error) {
      reloadScheduled = false
      throw error
    }
  }

  window.addEventListener("vite:preloadError", listener)
  return () => {
    window.removeEventListener("vite:preloadError", listener)
  }
}
