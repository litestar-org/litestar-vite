import fs from "node:fs"
import path from "node:path"
import { afterEach, describe, expect, it } from "vitest"

import { emitChannelsTypes, generateChannelsTs } from "../../src/shared/emit-channels-types.js"

const tmpDirs: string[] = []

const createTmpDir = (): string => {
  const dir = fs.mkdtempSync(path.join(process.cwd(), "vitest-channels-emit-"))
  tmpDirs.push(dir)
  return dir
}

const fixtureDoc = {
  asyncapi: "3.0.0",
  info: {
    title: "Chat & Notifications Realtime API",
    version: "2.1.0",
  },
  channels: {
    ws_chat: {
      address: "/ws/chat/{room_id}",
      title: "chat_handler Channel",
      parameters: {
        room_id: { description: "Path parameter room_id" },
      },
      messages: {
        inbound: {
          name: "ws_chatInbound",
          payload: { $ref: "#/components/schemas/InboundMessage" },
        },
        outbound: {
          name: "ws_chatOutbound",
          payload: { $ref: "#/components/schemas/OutboundMessage" },
        },
      },
      bindings: {
        ws: {},
      },
    },
    notifications: {
      address: "notifications",
      title: "Notifications Channel",
      messages: {
        message: {
          name: "notificationsMessage",
          payload: { type: "string" },
        },
      },
    },
    stream_events: {
      address: "/stream/events",
      title: "Events SSE Stream",
      messages: {
        event: {
          name: "stream_eventsEvent",
          payload: { $ref: "#/components/schemas/ServerEvent" },
        },
      },
      bindings: {
        http: {},
      },
    },
  },
  components: {
    schemas: {
      InboundMessage: {
        type: "object",
        properties: {
          room_id: { type: "string" },
          content: { type: "string" },
        },
        required: ["room_id", "content"],
      },
      OutboundMessage: {
        type: "object",
        properties: {
          id: { type: "integer" },
          content: { type: "string" },
          timestamp: { type: "number" },
        },
        required: ["id", "content"],
      },
      ServerEvent: {
        type: "object",
        properties: {
          event_type: { enum: ["join", "leave", "alert"] },
          metadata: { type: "object" },
        },
        required: ["event_type"],
      },
    },
  },
  operations: {
    receive_ws_chat: { action: "receive", channel: { $ref: "#/channels/ws_chat" }, messages: [{ $ref: "#/channels/ws_chat/messages/inbound" }] },
    send_ws_chat: { action: "send", channel: { $ref: "#/channels/ws_chat" }, messages: [{ $ref: "#/channels/ws_chat/messages/outbound" }] },
    send_notifications: { action: "send", channel: { $ref: "#/channels/notifications" }, messages: [{ $ref: "#/channels/notifications/messages/message" }] },
    receive_notifications: { action: "receive", channel: { $ref: "#/channels/notifications" }, messages: [{ $ref: "#/channels/notifications/messages/message" }] },
    stream_stream_events: { action: "send", channel: { $ref: "#/channels/stream_events" }, messages: [{ $ref: "#/channels/stream_events/messages/event" }] },
  },
}

afterEach(() => {
  for (const dir of tmpDirs) {
    try {
      fs.rmSync(dir, { recursive: true, force: true })
    } catch {
      // ignore
    }
  }
  tmpDirs.length = 0
})

describe("emitChannelsTypes", () => {
  it("returns false if asyncapi.json does not exist", async () => {
    const tmpDir = createTmpDir()
    const nonExistentPath = path.join(tmpDir, "missing-asyncapi.json")
    const result = await emitChannelsTypes(nonExistentPath, tmpDir)
    expect(result).toBe(false)
  })

  it("returns false if asyncapi.json contains invalid JSON", async () => {
    const tmpDir = createTmpDir()
    const badPath = path.join(tmpDir, "bad-asyncapi.json")
    fs.writeFileSync(badPath, "{ invalid json", "utf-8")
    const result = await emitChannelsTypes(badPath, tmpDir)
    expect(result).toBe(false)
  })

  it("emitted channels.ts matches the committed type fixture", () => {
    const emitted = generateChannelsTs(fixtureDoc)
    const fixturePath = path.resolve(import.meta.dirname, "../types/generated-channels.fixture.ts")
    const fixtureContent = fs.readFileSync(fixturePath, "utf-8")
    expect(emitted).toBe(fixtureContent)
  })

  it("generates channels.ts from complete AsyncAPI document", async () => {
    const tmpDir = createTmpDir()
    const asyncapiPath = path.join(tmpDir, "asyncapi.json")

    fs.writeFileSync(asyncapiPath, JSON.stringify(fixtureDoc, null, 2), "utf-8")

    const changed = await emitChannelsTypes(asyncapiPath, tmpDir)
    expect(changed).toBe(true)

    const outFile = path.join(tmpDir, "channels.ts")
    expect(fs.existsSync(outFile)).toBe(true)
    const content = fs.readFileSync(outFile, "utf-8")

    // Component schemas
    expect(content).toContain("export interface InboundMessage {")
    expect(content).toContain("room_id: string;")
    expect(content).toContain("content: string;")

    expect(content).toContain("export interface OutboundMessage {")
    expect(content).toContain("id: number;")
    expect(content).toContain("timestamp?: number;")

    expect(content).toContain("export interface ServerEvent {")
    expect(content).toContain('event_type: "join" | "leave" | "alert";')
    expect(content).toContain("metadata?: Record<string, unknown>;")

    // RealtimeChannels registry
    expect(content).toContain("export interface RealtimeChannels {")
    expect(content).toContain('"ws_chat": {')
    expect(content).toContain('address: "/ws/chat/{room_id}";')
    expect(content).toContain('protocol: "websocket";')
    expect(content).toContain("room_id: string;")
    expect(content).toContain("send: InboundMessage;")
    expect(content).toContain("receive: OutboundMessage;")

    expect(content).toContain('"notifications": {')
    expect(content).toContain('address: "notifications";')
    expect(content).toContain('protocol: "channels";')
    expect(content).toContain("params: Record<string, never>;")
    expect(content).toContain("send: string;")
    expect(content).toContain("receive: string;")

    expect(content).toContain('"stream_events": {')
    expect(content).toContain('address: "/stream/events";')
    expect(content).toContain('protocol: "sse";')
    expect(content).toContain("send: never;")
    expect(content).toContain("receive: ServerEvent;")

    // Helpers
    expect(content).toContain("export type ChannelKey = keyof RealtimeChannels;")
    expect(content).toContain('export type ChannelAddress = RealtimeChannels[ChannelKey]["address"];')
    expect(content).toContain("export const CHANNEL_METADATA: Record<ChannelKey, ChannelMetadata> = {")
    expect(content).toContain('"ws_chat": { address: "/ws/chat/{room_id}", protocol: "websocket" }')
  })

  it("writes to custom channelsTsPath", async () => {
    const tmpDir = createTmpDir()
    const asyncapiPath = path.join(tmpDir, "asyncapi.json")
    const customOut = path.join(tmpDir, "custom", "my-channels.ts")

    const doc = {
      asyncapi: "3.0.0",
      channels: {},
    }
    fs.writeFileSync(asyncapiPath, JSON.stringify(doc), "utf-8")

    const changed = await emitChannelsTypes(asyncapiPath, tmpDir, customOut)
    expect(changed).toBe(true)
    expect(fs.existsSync(customOut)).toBe(true)
  })

  it("reports false when file is unchanged on subsequent run", async () => {
    const tmpDir = createTmpDir()
    const asyncapiPath = path.join(tmpDir, "asyncapi.json")
    const doc = {
      asyncapi: "3.0.0",
      channels: {
        feed: {
          address: "feed",
        },
      },
    }
    fs.writeFileSync(asyncapiPath, JSON.stringify(doc), "utf-8")

    const firstRun = await emitChannelsTypes(asyncapiPath, tmpDir)
    expect(firstRun).toBe(true)

    const secondRun = await emitChannelsTypes(asyncapiPath, tmpDir)
    expect(secondRun).toBe(false)
  })

  it("falls back to a single message when the document has no operations", async () => {
    const tmpDir = createTmpDir()
    const asyncapiPath = path.join(tmpDir, "asyncapi.json")

    const doc = {
      asyncapi: "3.0.0",
      channels: {
        chat: {
          address: "/chat",
          bindings: { ws: {} },
          messages: {
            msg: {
              name: "ChatMessage",
              payload: { type: "string" },
            },
          },
        },
        sse_feed: {
          address: "/sse/feed",
          bindings: { http: {} },
          messages: {
            item: {
              name: "FeedItem",
              payload: { type: "number" },
            },
          },
        },
      },
    }
    fs.writeFileSync(asyncapiPath, JSON.stringify(doc, null, 2), "utf-8")

    const changed = await emitChannelsTypes(asyncapiPath, tmpDir)
    expect(changed).toBe(true)

    const outFile = path.join(tmpDir, "channels.ts")
    const content = fs.readFileSync(outFile, "utf-8")

    expect(content).toContain('"chat": {')
    expect(content).toContain("send: string;")
    expect(content).toContain("receive: string;")

    expect(content).toContain('"sse_feed": {')
    expect(content).toContain("send: never;")
    expect(content).toContain("receive: number;")
  })

  it("emits never for a channel with no resolvable operations or messages", async () => {
    const tmpDir = createTmpDir()
    const asyncapiPath = path.join(tmpDir, "asyncapi.json")

    const doc = {
      asyncapi: "3.0.0",
      channels: {
        empty_channel: {
          address: "/empty",
          bindings: { ws: {} },
        },
      },
    }
    fs.writeFileSync(asyncapiPath, JSON.stringify(doc, null, 2), "utf-8")

    const changed = await emitChannelsTypes(asyncapiPath, tmpDir)
    expect(changed).toBe(true)

    const outFile = path.join(tmpDir, "channels.ts")
    const content = fs.readFileSync(outFile, "utf-8")

    expect(content).toContain('"empty_channel": {')
    expect(content).toContain("send: never;")
    expect(content).toContain("receive: never;")

    const registryMatch = content.match(/export interface RealtimeChannels \{([\s\S]*?)\}/)
    expect(registryMatch).not.toBeNull()
    expect(registryMatch![1]).not.toContain("unknown")
  })

  it("resolves broadcast-keyed message with send operation to receive payload and send never", async () => {
    const tmpDir = createTmpDir()
    const asyncapiPath = path.join(tmpDir, "asyncapi.json")

    const doc = {
      asyncapi: "3.0.0",
      channels: {
        broadcast_topic: {
          address: "/topics/broadcast",
          bindings: { ws: {} },
          messages: {
            broadcast: {
              name: "BroadcastEvent",
              payload: {
                type: "object",
                properties: {
                  event: { type: "string" },
                  count: { type: "integer" },
                },
                required: ["event"],
              },
            },
          },
        },
      },
      operations: {
        send_broadcast: {
          action: "send",
          channel: { $ref: "#/channels/broadcast_topic" },
          messages: [{ $ref: "#/channels/broadcast_topic/messages/broadcast" }],
        },
      },
    }
    fs.writeFileSync(asyncapiPath, JSON.stringify(doc, null, 2), "utf-8")

    const changed = await emitChannelsTypes(asyncapiPath, tmpDir)
    expect(changed).toBe(true)

    const outFile = path.join(tmpDir, "channels.ts")
    const content = fs.readFileSync(outFile, "utf-8")

    expect(content).toContain('"broadcast_topic": {')
    expect(content).toContain("send: never;")
    expect(content).toContain("receive: {")
    expect(content).toContain("event: string;")
    expect(content).toContain("count?: number;")

    const registryMatch = content.match(/export interface RealtimeChannels \{([\s\S]*?)\}/)
    expect(registryMatch).not.toBeNull()
    expect(registryMatch![1]).not.toContain("unknown")
  })

  it("sanitises invalid characters in schema names", () => {
    const doc = {
      asyncapi: "3.0.0",
      channels: {
        chat: {
          address: "/chat",
          messages: {
            msg: {
              payload: { $ref: "#/components/schemas/Response[Item]" },
            },
          },
        },
      },
      components: {
        schemas: {
          "Response[Item]": {
            type: "object",
            properties: {
              value: { type: "string" },
            },
          },
        },
      },
    }
    const content = generateChannelsTs(doc)
    expect(content).toContain("export interface Response_Item {")
    expect(content).toContain("receive: Response_Item;")
    expect(content).not.toContain("Response[Item]")
    expect(content).not.toMatch(/export\s+(interface|type)\s+[^{\n=]*[[\].-]/)
  })

  it("prefixes schema names that collide with emitter declarations", () => {
    const doc = {
      asyncapi: "3.0.0",
      channels: {
        chat: {
          address: "/chat",
          messages: {
            msg: {
              payload: { $ref: "#/components/schemas/RealtimeChannels" },
            },
          },
        },
      },
      components: {
        schemas: {
          RealtimeChannels: {
            type: "object",
            properties: {
              room: { type: "string" },
            },
          },
        },
      },
    }
    const content = generateChannelsTs(doc)
    expect(content).toContain("export interface Schema_RealtimeChannels {")
    const matches = content.match(/export interface RealtimeChannels \{/g)
    expect(matches).toHaveLength(1)
  })

  it("de-collides distinct schema names that sanitise identically", () => {
    const doc = {
      asyncapi: "3.0.0",
      channels: {},
      components: {
        schemas: {
          "A.B": {
            type: "object",
            properties: { a: { type: "string" } },
          },
          A_B: {
            type: "object",
            properties: { b: { type: "string" } },
          },
        },
      },
    }
    const content = generateChannelsTs(doc)
    expect(content).toContain("export interface A_B {")
    expect(content).toContain("export interface A_B_2 {")
  })

  it("returns false and writes nothing for an unresolved $ref", async () => {
    const tmpDir = createTmpDir()
    const asyncapiPath = path.join(tmpDir, "asyncapi.json")
    const doc = {
      asyncapi: "3.0.0",
      channels: {
        chat: {
          address: "/chat",
          messages: {
            msg: {
              payload: { $ref: "#/components/schemas/Missing" },
            },
          },
        },
      },
      components: {
        schemas: {},
      },
    }
    fs.writeFileSync(asyncapiPath, JSON.stringify(doc, null, 2), "utf-8")

    const changed = await emitChannelsTypes(asyncapiPath, tmpDir)
    expect(changed).toBe(false)
    const outFile = path.join(tmpDir, "channels.ts")
    expect(fs.existsSync(outFile)).toBe(false)
  })

  it("emits a valid identifier for a schema name starting with a digit", () => {
    const doc = {
      asyncapi: "3.0.0",
      channels: {},
      components: {
        schemas: {
          "2FAToken": {
            type: "object",
            properties: { token: { type: "string" } },
          },
        },
      },
    }
    const content = generateChannelsTs(doc)
    expect(content).toContain("export interface _2FAToken {")
  })

  it("emits byte-identical output for key-shuffled documents", () => {
    const docA = {
      asyncapi: "3.0.0",
      channels: {
        channel_b: {
          address: "/b",
          bindings: { ws: {} },
          messages: {
            msg: {
              payload: {
                type: "object",
                properties: {
                  z: { type: "string" },
                  a: { type: "number" },
                },
              },
            },
          },
        },
        channel_a: {
          address: "/a",
          bindings: { http: {} },
          messages: {
            msg: {
              payload: { $ref: "#/components/schemas/SchemaZ" },
            },
          },
        },
      },
      components: {
        schemas: {
          SchemaZ: {
            type: "object",
            properties: {
              field_2: { type: "string" },
              field_1: { type: "number" },
            },
          },
          SchemaA: {
            type: "object",
            properties: {
              y: { type: "boolean" },
              x: { type: "string" },
            },
          },
        },
      },
    }

    const docB = {
      asyncapi: "3.0.0",
      channels: {
        channel_a: {
          address: "/a",
          bindings: { http: {} },
          messages: {
            msg: {
              payload: { $ref: "#/components/schemas/SchemaZ" },
            },
          },
        },
        channel_b: {
          address: "/b",
          bindings: { ws: {} },
          messages: {
            msg: {
              payload: {
                type: "object",
                properties: {
                  a: { type: "number" },
                  z: { type: "string" },
                },
              },
            },
          },
        },
      },
      components: {
        schemas: {
          SchemaA: {
            type: "object",
            properties: {
              x: { type: "string" },
              y: { type: "boolean" },
            },
          },
          SchemaZ: {
            type: "object",
            properties: {
              field_1: { type: "number" },
              field_2: { type: "string" },
            },
          },
        },
      },
    }

    const outputA = generateChannelsTs(docA)
    const outputB = generateChannelsTs(docB)
    expect(outputA).toBe(outputB)
  })

  it("handles Draft07 nullable type arrays, tuples, const, MultiFormatSchema, and boolean schemas", () => {
    const doc = {
      asyncapi: "3.1.0",
      channels: {
        ws_draft07: {
          address: "/ws/draft07",
          bindings: { ws: {} },
          messages: {
            inMsg: {
              payload: {
                schemaFormat: "application/schema+json;version=draft-07",
                schema: { $ref: "#/components/schemas/Draft07Payload" },
              },
            },
            outMsg: {
              payload: {
                schemaFormat: "application/vnd.apache.avro;version=1.9.0",
                schema: "record AvroMsg { string id; }",
              },
            },
            neverMsg: {
              payload: false,
            },
            anyMsg: {
              payload: true,
            },
          },
        },
      },
      operations: {
        recv_in: {
          action: "receive" as const,
          channel: { $ref: "#/channels/ws_draft07" },
          messages: [{ $ref: "#/channels/ws_draft07/messages/inMsg" }],
        },
        send_out: {
          action: "send" as const,
          channel: { $ref: "#/channels/ws_draft07" },
          messages: [{ $ref: "#/channels/ws_draft07/messages/outMsg" }, { $ref: "#/channels/ws_draft07/messages/neverMsg" }],
        },
      },
      components: {
        schemas: {
          Draft07Payload: {
            schemaFormat: "application/schema+json;version=draft-07",
            schema: {
              type: "object",
              properties: {
                opt_str: { type: ["string", "null"] },
                opt_obj: {
                  type: ["object", "null"],
                  properties: { active: { type: "boolean" } },
                  required: ["active"],
                },
                opt_arr: { type: ["array", "null"], items: { type: "integer" } },
                fixed_pair: {
                  type: "array",
                  items: [{ type: "string" }, { type: "integer" }],
                  minItems: 2,
                  maxItems: 2,
                },
                strict_pair: {
                  type: "array",
                  items: [{ type: "boolean" }, { type: "string" }],
                  additionalItems: false,
                },
                rest_tuple: {
                  type: "array",
                  items: [{ type: "string" }],
                  additionalItems: { type: "number" },
                },
                open_tuple: {
                  type: "array",
                  items: [{ type: "string" }],
                  additionalItems: true,
                },
                kind: { const: "event" },
                empty_closed: { type: "object", additionalProperties: false },
                allow_any: true,
                allow_none: false,
              },
              required: ["opt_str", "fixed_pair", "strict_pair", "rest_tuple", "open_tuple", "kind", "empty_closed", "allow_any", "allow_none"],
            },
          },
          NullableRecord: {
            type: ["object", "null"],
            properties: {
              id: { type: "string" },
            },
            required: ["id"],
          },
          BooleanTrue: true,
          BooleanFalse: false,
        },
      },
    }

    const content = generateChannelsTs(doc)

    expect(content).toContain("export interface Draft07Payload {")
    expect(content).toContain("opt_str: string | null;")
    expect(content).toContain("opt_obj?: {\n    active: boolean;\n  } | null;")
    expect(content).toContain("opt_arr?: (number)[] | null;")
    expect(content).toContain("fixed_pair: [string, number];")
    expect(content).toContain("strict_pair: [boolean, string];")
    expect(content).toContain("rest_tuple: [string, ...(number)[]];")
    expect(content).toContain("open_tuple: [string, ...unknown[]];")
    expect(content).toContain('kind: "event";')
    expect(content).toContain("empty_closed: Record<string, never>;")
    expect(content).toContain("allow_any: unknown;")
    expect(content).toContain("allow_none: never;")
    expect(content).toContain("export type NullableRecord = {\n  id: string;\n} | null;")
    expect(content).toContain("export type BooleanTrue = unknown;")
    expect(content).toContain("export type BooleanFalse = never;")
    expect(content).toContain("send: Draft07Payload;")
    expect(content).toContain("receive: never | unknown;")
  })

  it("resolves op.reply same-channel, cross-channel, component replies, and JSON-Pointer escaped refs", () => {
    const doc = {
      asyncapi: "3.1.0",
      channels: {
        ws_rpc: {
          address: "/ws/rpc",
          bindings: { ws: {} },
          messages: {
            "req/v1": { payload: { $ref: "#/components/schemas/Rpc~1Request" } },
            "ack~ok": { $ref: "#/components/messages/AckMessage" },
          },
        },
        ws_results: {
          address: "/ws/results",
          bindings: { ws: {} },
          messages: {
            "res/v1": { payload: { type: "number" } },
          },
        },
      },
      operations: {
        rpc_call: {
          action: "receive" as const,
          channel: { $ref: "#/channels/ws_rpc" },
          messages: [{ $ref: "#/channels/ws_rpc/messages/req~1v1" }],
          reply: {
            messages: [{ $ref: "#/channels/ws_rpc/messages/ack~0ok" }],
          },
        },
        rpc_async_call: {
          action: "receive" as const,
          channel: { $ref: "#/channels/ws_rpc" },
          messages: [{ $ref: "#/channels/ws_rpc/messages/req%2Fv1" }],
          reply: {
            $ref: "#/components/replies/AsyncResultReply",
          },
        },
      },
      components: {
        schemas: {
          "Rpc/Request": {
            type: "object",
            properties: { method: { type: "string" } },
            required: ["method"],
          },
        },
        messages: {
          AckMessage: {
            payload: { type: "boolean" },
          },
        },
        replies: {
          AsyncResultReply: {
            channel: { $ref: "#/channels/ws_results" },
            messages: [{ $ref: "#/channels/ws_results/messages/res~1v1" }],
          },
        },
      },
    }

    const content = generateChannelsTs(doc)

    expect(content).toContain("export interface Rpc_Request {")
    expect(content).toContain(
      '"ws_rpc": {\n    address: "/ws/rpc";\n    protocol: "websocket";\n    params: Record<string, never>;\n    send: Rpc_Request;\n    receive: boolean;\n  };',
    )
    expect(content).toContain(
      '"ws_results": {\n    address: "/ws/results";\n    protocol: "websocket";\n    params: Record<string, never>;\n    send: never;\n    receive: number;\n  };',
    )
  })
})
