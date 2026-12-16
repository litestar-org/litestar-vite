/**
 * Generate strongly typed channel definitions from AsyncAPI 3.x specifications.
 *
 * This module generates `channels.ts` which provides typed contracts for:
 * - WebSocket routes (@websocket, @websocket_listener)
 * - ChannelsPlugin broadcast topics
 * - ServerSentEvent streams
 */
import fs from "node:fs"
import path from "node:path"

import { writeIfChanged } from "./write-if-changed.js"

interface AsyncAPIMessageDoc {
  $ref?: string
  name?: string
  title?: string
  summary?: string
  description?: string
  contentType?: string
  payload?: any
}

interface AsyncAPIChannelDoc {
  address?: string
  title?: string
  summary?: string
  description?: string
  parameters?: Record<string, { description?: string }>
  messages?: Record<string, AsyncAPIMessageDoc>
  bindings?: Record<string, Record<string, unknown>>
}

interface AsyncAPIReplyDoc {
  $ref?: string
  channel?: { $ref?: string }
  messages?: { $ref?: string }[]
}

interface AsyncAPIOperationDoc {
  action?: "send" | "receive"
  channel?: { $ref?: string }
  messages?: { $ref?: string }[]
  reply?: AsyncAPIReplyDoc
}

interface AsyncAPIDoc {
  asyncapi: string
  info?: {
    title?: string
    version?: string
    description?: string
  }
  channels?: Record<string, AsyncAPIChannelDoc>
  operations?: Record<string, AsyncAPIOperationDoc>
  components?: {
    schemas?: Record<string, any>
    messages?: Record<string, AsyncAPIMessageDoc>
    replies?: Record<string, AsyncAPIReplyDoc>
    operationReplies?: Record<string, AsyncAPIReplyDoc>
  }
}

const EMITTER_RESERVED_IDENTIFIERS = new Set([
  "RealtimeChannels",
  "ChannelKey",
  "ChannelAddress",
  "ChannelProtocol",
  "ChannelParams",
  "ChannelSendPayload",
  "ChannelReceivePayload",
  "ChannelMetadata",
  "CHANNEL_METADATA",
])

const TS_RESERVED_WORDS = new Set([
  "any",
  "as",
  "boolean",
  "break",
  "case",
  "catch",
  "class",
  "const",
  "continue",
  "debugger",
  "declare",
  "default",
  "delete",
  "do",
  "else",
  "enum",
  "export",
  "extends",
  "false",
  "finally",
  "for",
  "function",
  "if",
  "implements",
  "import",
  "in",
  "instanceof",
  "interface",
  "let",
  "never",
  "new",
  "null",
  "number",
  "package",
  "private",
  "protected",
  "public",
  "return",
  "static",
  "string",
  "super",
  "switch",
  "symbol",
  "this",
  "throw",
  "true",
  "try",
  "type",
  "typeof",
  "unknown",
  "var",
  "void",
  "while",
  "with",
  "yield",
])

function formatPropName(name: string): string {
  if (/^[a-zA-Z_$][a-zA-Z0-9_$]*$/.test(name)) {
    return name
  }
  return JSON.stringify(name)
}

function toTypeIdentifier(rawName: string): string {
  let name = rawName.replace(/[^A-Za-z0-9_$]+/g, "_").replace(/_+$/, "")
  if (!name || name === "_") {
    return "Schema"
  }
  if (/^[0-9]/.test(name)) {
    name = `_${name}`
  }
  if (EMITTER_RESERVED_IDENTIFIERS.has(name) || TS_RESERVED_WORDS.has(name)) {
    name = `Schema_${name}`
  }
  return name
}

function buildSchemaNameRegistry(schemas: Record<string, any>): Map<string, string> {
  const registry = new Map<string, string>()
  const usedIdentifiers = new Set<string>(EMITTER_RESERVED_IDENTIFIERS)
  const keys = Object.keys(schemas).toSorted()

  for (const rawName of keys) {
    const baseIdentifier = toTypeIdentifier(rawName)
    let identifier = baseIdentifier
    let counter = 2
    while (usedIdentifiers.has(identifier)) {
      identifier = `${baseIdentifier}_${counter}`
      counter++
    }
    usedIdentifiers.add(identifier)
    registry.set(rawName, identifier)
  }

  return registry
}

function unescapeJsonPointerToken(token: string): string {
  let decoded = token
  try {
    decoded = decodeURIComponent(token)
  } catch {
    decoded = token
  }
  return decoded.replace(/~1/g, "/").replace(/~0/g, "~")
}

function isMultiFormatSchema(value: unknown): value is { schemaFormat: string; schema: unknown } {
  return typeof value === "object" && value !== null && typeof (value as Record<string, unknown>).schemaFormat === "string" && "schema" in value
}

function isJsonSchemaFormat(schemaFormat: string): boolean {
  const lower = schemaFormat.toLowerCase()
  return lower.includes("json") || lower.includes("asyncapi") || lower.includes("openapi")
}

function unwrapSchema(schema: any): { unwrapped: any; opaque: boolean } {
  let current = schema
  const seen = new Set<unknown>()
  while (isMultiFormatSchema(current) && !seen.has(current)) {
    seen.add(current)
    if (!isJsonSchemaFormat(current.schemaFormat)) {
      return { unwrapped: undefined, opaque: true }
    }
    current = current.schema
  }
  return { unwrapped: current, opaque: false }
}

function sortUnionMembers(members: Iterable<string>): string[] {
  const unique = new Set<string>(members)
  const hasNull = unique.delete("null")
  const sorted = [...unique].toSorted()
  if (hasNull) {
    sorted.push("null")
  }
  return sorted
}

function jsonSchemaToTs(schema: any, indentLevel = 0, registry?: Map<string, string>): string {
  const { unwrapped: current, opaque } = unwrapSchema(schema)
  if (opaque) return "unknown"
  if (current === true) return "unknown"
  if (current === false) return "never"
  if (!current || typeof current !== "object") return "unknown"

  if (current.$ref) {
    const ref = String(current.$ref)
    const rawName = ref.replace(/^#\/(components\/schemas|\$defs|definitions)\//, "")
    const resolved = registry?.get(rawName) ?? registry?.get(unescapeJsonPointerToken(rawName))
    if (!resolved) {
      throw new Error(`Unresolved AsyncAPI $ref: ${ref}`)
    }
    return resolved
  }

  if ("const" in current) {
    return JSON.stringify(current.const) ?? "unknown"
  }

  if (current.enum && Array.isArray(current.enum)) {
    return current.enum.map((v: any) => JSON.stringify(v)).join(" | ") || "never"
  }

  if (current.anyOf && Array.isArray(current.anyOf)) {
    return current.anyOf
      .map((s: any) => `(${jsonSchemaToTs(s, indentLevel, registry)})`)
      .toSorted()
      .join(" | ")
  }

  if (current.oneOf && Array.isArray(current.oneOf)) {
    return current.oneOf
      .map((s: any) => `(${jsonSchemaToTs(s, indentLevel, registry)})`)
      .toSorted()
      .join(" | ")
  }

  if (current.allOf && Array.isArray(current.allOf)) {
    return current.allOf
      .map((s: any) => `(${jsonSchemaToTs(s, indentLevel, registry)})`)
      .toSorted()
      .join(" & ")
  }

  const type = current.type
  if (Array.isArray(type)) {
    if (type.length === 0) return "never"
    const rendered = type.map((memberType: unknown) => jsonSchemaToTs({ ...current, type: memberType }, indentLevel, registry))
    return sortUnionMembers(rendered).join(" | ")
  }

  if (type === "string") return "string"
  if (type === "number" || type === "integer") return "number"
  if (type === "boolean") return "boolean"
  if (type === "null") return "null"

  if (type === "array" || (!type && current.items !== undefined)) {
    if (Array.isArray(current.items)) {
      const tupleParts = current.items.map((item: any) => jsonSchemaToTs(item, indentLevel, registry))
      const isFixedLength = current.additionalItems === false || (typeof current.maxItems === "number" && current.maxItems <= current.items.length)
      if (!isFixedLength) {
        if (current.additionalItems === undefined || current.additionalItems === true) {
          tupleParts.push("...unknown[]")
        } else {
          const restTs = jsonSchemaToTs(current.additionalItems, indentLevel, registry)
          tupleParts.push(`...(${restTs})[]`)
        }
      }
      return `[${tupleParts.join(", ")}]`
    }
    const items = current.items !== undefined ? jsonSchemaToTs(current.items, indentLevel, registry) : "unknown"
    return `(${items})[]`
  }

  if (type === "object" || current.properties) {
    const props = current.properties || {}
    const required = Array.isArray(current.required) ? new Set(current.required) : new Set()
    const propKeys = Object.keys(props).toSorted()

    if (propKeys.length === 0) {
      if (current.additionalProperties === false) {
        return "Record<string, never>"
      }
      if (current.additionalProperties && typeof current.additionalProperties === "object") {
        return `Record<string, ${jsonSchemaToTs(current.additionalProperties, indentLevel, registry)}>`
      }
      return "Record<string, unknown>"
    }

    const indent = "  ".repeat(indentLevel + 1)
    const closingIndent = "  ".repeat(indentLevel)
    const lines = propKeys.map((key) => {
      const isReq = required.has(key)
      const propTs = jsonSchemaToTs(props[key], indentLevel + 1, registry)
      return `${indent}${formatPropName(key)}${isReq ? "" : "?"}: ${propTs};`
    })
    return `{\n${lines.join("\n")}\n${closingIndent}}`
  }

  return "unknown"
}

function renderComponentSchemas(schemas: Record<string, any>, registry: Map<string, string>): string[] {
  const lines: string[] = []
  const keys = Object.keys(schemas).toSorted()

  for (const name of keys) {
    const rawSchema = schemas[name]
    const { unwrapped: schema, opaque } = unwrapSchema(rawSchema)
    const identifier = registry.get(name) ?? toTypeIdentifier(name)
    const isPlainObject =
      !opaque &&
      schema !== null &&
      typeof schema === "object" &&
      (schema.type === "object" || (Array.isArray(schema.type) && schema.type.length === 1 && schema.type[0] === "object"))

    if (isPlainObject && schema.properties && Object.keys(schema.properties).length > 0) {
      const required = Array.isArray(schema.required) ? new Set(schema.required) : new Set()
      const propLines = Object.keys(schema.properties)
        .toSorted()
        .map((propName) => {
          const isReq = required.has(propName)
          const propTs = jsonSchemaToTs(schema.properties[propName], 1, registry)
          return `  ${formatPropName(propName)}${isReq ? "" : "?"}: ${propTs};`
        })
      lines.push(`export interface ${identifier} {\n${propLines.join("\n")}\n}`, "")
    } else {
      lines.push(`export type ${identifier} = ${jsonSchemaToTs(rawSchema, 0, registry)};`, "")
    }
  }

  return lines
}

function parseChannelRef(ref: string | undefined): string | null {
  if (!ref || !ref.startsWith("#/channels/")) {
    return null
  }
  return unescapeJsonPointerToken(ref.slice("#/channels/".length))
}

function parseChannelMessageRef(ref: string | undefined): { channelKey: string; messageKey: string } | null {
  if (!ref || !ref.startsWith("#/channels/")) {
    return null
  }
  const remainder = ref.slice("#/channels/".length)
  const splitIdx = remainder.lastIndexOf("/messages/")
  if (splitIdx === -1) {
    return null
  }
  const rawChannel = remainder.slice(0, splitIdx)
  const rawMessage = remainder.slice(splitIdx + "/messages/".length)
  return {
    channelKey: unescapeJsonPointerToken(rawChannel),
    messageKey: unescapeJsonPointerToken(rawMessage),
  }
}

function resolveReplyObject(reply: AsyncAPIReplyDoc | undefined, doc: AsyncAPIDoc): AsyncAPIReplyDoc | undefined {
  if (!reply || typeof reply !== "object") {
    return undefined
  }
  if (!reply.$ref) {
    return reply
  }
  const ref = String(reply.$ref)
  const match = ref.match(/^#\/components\/(operationReplies|replies)\/(.+)$/)
  if (!match) {
    return undefined
  }
  const section = match[1] === "operationReplies" ? doc.components?.operationReplies : doc.components?.replies
  if (!section) {
    return undefined
  }
  return section[match[2]] ?? section[unescapeJsonPointerToken(match[2])]
}

function resolveMessageObject(msg: AsyncAPIMessageDoc | undefined, doc: AsyncAPIDoc): AsyncAPIMessageDoc | undefined {
  if (!msg || typeof msg !== "object") {
    return undefined
  }
  if (!msg.$ref) {
    return msg
  }
  const ref = String(msg.$ref)
  const match = ref.match(/^#\/components\/messages\/(.+)$/)
  if (!match || !doc.components?.messages) {
    return undefined
  }
  return doc.components.messages[match[1]] ?? doc.components.messages[unescapeJsonPointerToken(match[1])]
}

/**
 * Resolve client-perspective send and receive message keys for a channel.
 *
 * Operations in AsyncAPI 3.x use application-relative action semantics:
 * - `action: "receive"` means inbound to the server, which is client `send`;
 *   its `reply` messages travel back to the client (`receive`).
 * - `action: "send"` means outbound from the server, which is client `receive`;
 *   its `reply` messages travel back to the server (`send`).
 *
 * Fallback behavior when no operation or reply in `doc.operations` references this channel:
 * - If `channel.messages` has exactly one entry:
 *   - If the channel has `bindings.http` (SSE, unidirectional server-to-client),
 *     that single key is assigned to `clientReceiveKeys`, while `clientSendKeys` remains empty.
 *   - Otherwise, that single key is assigned to both `clientSendKeys` and `clientReceiveKeys`.
 * - If `channel.messages` has zero or multiple messages and no matching operations,
 *   returns empty arrays for both directions (resulting in `never`).
 */
function resolveChannelDirections(channelKey: string, doc: AsyncAPIDoc): { clientSendKeys: string[]; clientReceiveKeys: string[] } {
  const operations = Object.entries(doc.operations ?? {})
  const sendKeySet = new Set<string>()
  const receiveKeySet = new Set<string>()
  let hasMatchedOp = false

  for (const [, op] of operations) {
    const opChannelKey = parseChannelRef(op.channel?.$ref)
    if (opChannelKey === channelKey) {
      hasMatchedOp = true
      for (const m of op.messages ?? []) {
        const parsed = parseChannelMessageRef(m.$ref)
        if (parsed && parsed.channelKey === channelKey) {
          if (op.action === "receive") {
            sendKeySet.add(parsed.messageKey)
          } else if (op.action === "send") {
            receiveKeySet.add(parsed.messageKey)
          }
        }
      }
    }

    const reply = resolveReplyObject(op.reply, doc)
    if (reply) {
      const replyChannelKey = parseChannelRef(reply.channel?.$ref) ?? opChannelKey
      if (replyChannelKey === channelKey) {
        hasMatchedOp = true
        for (const m of reply.messages ?? []) {
          const parsed = parseChannelMessageRef(m.$ref)
          if (parsed && parsed.channelKey === channelKey) {
            if (op.action === "receive") {
              receiveKeySet.add(parsed.messageKey)
            } else if (op.action === "send") {
              sendKeySet.add(parsed.messageKey)
            }
          }
        }
      }
    }
  }

  if (hasMatchedOp) {
    return {
      clientSendKeys: [...sendKeySet].toSorted(),
      clientReceiveKeys: [...receiveKeySet].toSorted(),
    }
  }

  const channel = doc.channels?.[channelKey]
  const messageEntries = Object.keys(channel?.messages ?? {})

  if (messageEntries.length === 1) {
    const singleKey = messageEntries[0]
    if (channel?.bindings?.http) {
      return {
        clientSendKeys: [],
        clientReceiveKeys: [singleKey],
      }
    }
    return {
      clientSendKeys: [singleKey],
      clientReceiveKeys: [singleKey],
    }
  }

  return {
    clientSendKeys: [],
    clientReceiveKeys: [],
  }
}

export function generateChannelsTs(doc: AsyncAPIDoc): string {
  const sections: string[] = [
    "/**",
    " * Generated Realtime Channels and Message Types from AsyncAPI 3.x.",
    " *",
    " * DO NOT EDIT DIRECTLY. This file is automatically generated by litestar-vite.",
    " */",
    "",
  ]

  const registry = buildSchemaNameRegistry(doc.components?.schemas ?? {})

  const schemas = doc.components?.schemas
  if (schemas && Object.keys(schemas).length > 0) {
    sections.push("// --- Component Schemas ---", "")
    sections.push(...renderComponentSchemas(schemas, registry))
  }

  const channels = doc.channels || {}
  const channelEntries: string[] = []
  const metadataEntries: string[] = []
  const sortedChannels = Object.entries(channels).toSorted(([a], [b]) => a.localeCompare(b))

  for (const [key, channel] of sortedChannels) {
    const address = channel.address || key
    let protocol: "websocket" | "sse" | "channels" = "channels"
    if (channel.bindings?.ws) {
      protocol = "websocket"
    } else if (channel.bindings?.http) {
      protocol = "sse"
    }

    const params = Object.keys(channel.parameters || {}).toSorted()
    const paramsType = params.length > 0 ? `{\n${params.map((p) => `      ${formatPropName(p)}: string;`).join("\n")}\n    }` : "Record<string, never>"

    const { clientSendKeys, clientReceiveKeys } = resolveChannelDirections(key, doc)

    const payloadUnion = (messageKeys: string[]): string => {
      const renderedTypes = new Set<string>()
      for (const msgKey of messageKeys) {
        const msg = resolveMessageObject(channel.messages?.[msgKey], doc)
        const payload = msg?.payload
        if (payload !== undefined && payload !== null) {
          renderedTypes.add(jsonSchemaToTs(payload, 2, registry))
        }
      }
      if (renderedTypes.size === 0) {
        return "never"
      }
      return Array.from(renderedTypes).toSorted().join(" | ")
    }

    const sendType = payloadUnion(clientSendKeys)
    const receiveType = payloadUnion(clientReceiveKeys)

    channelEntries.push(
      `  ${JSON.stringify(key)}: {`,
      `    address: ${JSON.stringify(address)};`,
      `    protocol: ${JSON.stringify(protocol)};`,
      `    params: ${paramsType};`,
      `    send: ${sendType};`,
      `    receive: ${receiveType};`,
      `  };`,
    )

    metadataEntries.push(`  ${JSON.stringify(key)}: { address: ${JSON.stringify(address)}, protocol: ${JSON.stringify(protocol)} },`)
  }

  sections.push(
    "// --- Realtime Channels Registry ---",
    "",
    "export interface RealtimeChannels {",
    ...channelEntries,
    "}",
    "",
    "export type ChannelKey = keyof RealtimeChannels;",
    "",
    'export type ChannelAddress = RealtimeChannels[ChannelKey]["address"];',
    "",
    'export type ChannelProtocol<K extends ChannelKey = ChannelKey> = RealtimeChannels[K]["protocol"];',
    "",
    'export type ChannelParams<K extends ChannelKey = ChannelKey> = RealtimeChannels[K]["params"];',
    "",
    'export type ChannelSendPayload<K extends ChannelKey = ChannelKey> = RealtimeChannels[K]["send"];',
    "",
    'export type ChannelReceivePayload<K extends ChannelKey = ChannelKey> = RealtimeChannels[K]["receive"];',
    "",
    "export interface ChannelMetadata {",
    "  address: string;",
    '  protocol: "websocket" | "sse" | "channels";',
    "}",
    "",
    "export const CHANNEL_METADATA: Record<ChannelKey, ChannelMetadata> = {",
    ...metadataEntries,
    "} as const;",
    "",
  )

  return sections.join("\n")
}

export async function emitChannelsTypes(
  asyncapiPath: string,
  outputDir: string,
  channelsTsPath?: string,
  projectRoot?: string,
  logger?: { warn?: (msg: string) => void; error?: (msg: string) => void },
  parsedDoc?: AsyncAPIDoc,
): Promise<boolean> {
  const root = projectRoot ?? process.cwd()
  let doc: AsyncAPIDoc
  if (parsedDoc !== undefined) {
    doc = parsedDoc
  } else {
    const resolvedAsyncapiPath = path.isAbsolute(asyncapiPath) ? asyncapiPath : path.resolve(root, asyncapiPath)

    if (!fs.existsSync(resolvedAsyncapiPath)) {
      return false
    }

    const rawContent = await fs.promises.readFile(resolvedAsyncapiPath, "utf-8")
    try {
      doc = JSON.parse(rawContent) as AsyncAPIDoc
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error)
      if (logger?.error) {
        logger.error(`Failed to parse ${resolvedAsyncapiPath}: ${msg}`)
      } else {
        // eslint-disable-next-line no-console
        console.warn(`litestar-vite: Failed to parse ${resolvedAsyncapiPath}: ${msg}`)
      }
      return false
    }
  }

  let content: string
  try {
    content = generateChannelsTs(doc)
  } catch (error) {
    const msg = error instanceof Error ? error.message : String(error)
    if (logger?.error) {
      logger.error(`Failed to generate channels.ts: ${msg}`)
    } else {
      // eslint-disable-next-line no-console
      console.warn(`litestar-vite: Failed to generate channels.ts: ${msg}`)
    }
    return false
  }

  const outFile = channelsTsPath
    ? path.isAbsolute(channelsTsPath)
      ? channelsTsPath
      : path.resolve(root, channelsTsPath)
    : path.resolve(outputDir.startsWith("/") ? outputDir : path.resolve(root, outputDir), "channels.ts")

  await fs.promises.mkdir(path.dirname(outFile), { recursive: true })
  const result = await writeIfChanged(outFile, content, { encoding: "utf-8" })

  return result.changed
}
