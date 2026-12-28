/**
 * Litestar Vite Helpers
 *
 * Utilities for working with Litestar applications from the frontend.
 * These helpers work in both SPA and template modes.
 *
 * @example
 * ```ts
 * // CSRF utilities
 * import { getCsrfToken, csrfFetch } from 'litestar-vite-plugin/helpers'
 *
 * const token = getCsrfToken()
 * await csrfFetch('/api/submit', { method: 'POST', body: JSON.stringify(data) })
 * ```
 *
 * @example
 * ```ts
 * // Route matching utilities
 * import { createRouteHelpers } from 'litestar-vite-plugin/helpers'
 * import { routeDefinitions } from '@/generated/routes'
 *
 * const { isCurrentRoute, currentRoute, toRoute, isRoute } = createRouteHelpers(routeDefinitions)
 *
 * // Highlight active nav items
 * if (isCurrentRoute('dashboard')) { ... }
 *
 * // Match with wildcards
 * if (isCurrentRoute('book_*')) { ... }
 * ```
 *
 * @example
 * ```ts
 * // Type-safe URL generation (from generated routes)
 * import { route } from '@/generated/routes'
 *
 * const url = route('user_detail', { user_id: 123 })  // Compile-time checked!
 * ```
 *
 * @module
 */

// CSRF utilities
export { csrfFetch, csrfHeaders, getCsrfHeaderName, getCsrfToken, type CsrfFetchOptions, type CsrfOptions } from "./csrf.js"
// Litestar Channels utilities
export {
  createChannelsStream,
  createTypedChannels,
  type ChannelMap,
  type ChannelMetadataEntry,
  type ChannelName,
  type ChannelsStreamOptions,
  type RealtimeChannelShape,
  type TypedChannelOptions,
  type TypedChannelsConfig,
} from "./channels.js"
// HTMX utilities
export { addDirective, registerHtmxExtension, setDebug as setHtmxDebug, swapJson, type HtmxExtensionOptions } from "./htmx.js"
// Vite stale-chunk preload error recovery
export {
  clearPreloadErrorState,
  DEFAULT_PRELOAD_ERROR_COOLDOWN_MS,
  DEFAULT_PRELOAD_ERROR_STORAGE_KEY,
  getPreloadErrorChunkKey,
  registerPreloadErrorHandler,
  type PreloadErrorHandlerOptions,
  type PreloadErrorStorage,
} from "./preload.js"
// Litestar Queues utilities
export { createQueueEventStream, QUEUE_SSE_EVENTS, type QueueEventStreamOptions, type QueueStreamTarget, type QueueStreamValue } from "./queues.js"
// Route matching utilities
export {
  type BoundRouteFunction,
  createRouteHelpers,
  currentRoute,
  formatRouteUrl,
  isCurrentRoute,
  isRoute,
  resolveWsUrl,
  type RouteDefinition,
  type RouteDefinitions,
  type RouteHelpers,
  toRoute,
  type WebSocketRouteNames,
  wsRoute,
  type WsRouteName,
  type WsRouteOptions,
} from "./routes.js"
// Realtime stream utilities
export { createEventStream, type EventStream, type EventStreamConfig, type EventStreamOptions, type StreamGap } from "./stream.js"
// Declarative realtime stream element
export { defineStreamElement, LitestarStreamElement, type StreamElementOptions } from "./stream-element.js"
