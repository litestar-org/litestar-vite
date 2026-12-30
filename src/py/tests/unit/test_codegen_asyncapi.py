"""Unit tests for AsyncAPI plugin discovery, normalization, and export."""

import importlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import msgspec
import pytest
from litestar import Litestar, WebSocket, get, websocket
from litestar.channels import ChannelsPlugin
from litestar.channels.backends.memory import MemoryChannelsBackend
from litestar.config.app import AppConfig
from litestar.handlers import websocket_listener
from litestar.params import FromPath
from litestar.plugins import InitPlugin
from litestar.response import ServerSentEvent
from litestar_asyncapi import AsyncAPIConfig, ChannelDefinition, DocsConfig, MessageDefinition, OperationDefinition
from litestar_asyncapi import AsyncAPIPlugin as RealAsyncAPIPlugin
from litestar_asyncapi.spec import Reference, Reply, Server

from litestar_vite.codegen import (
    ExportResult,
    asyncapi_docs_paths,
    export_asyncapi,
    export_integration_assets,
    extract_ws_server_url,
    find_asyncapi_plugin,
    generate_routes_json,
    normalize_asyncapi_document,
    resolve_asyncapi_document,
)
from litestar_vite.config import PathConfig, TypeGenConfig, ViteConfig
from litestar_vite.plugin import VitePlugin


def _asyncapi_generator_supported() -> bool:
    """Return whether ``litestar_asyncapi.asyncapi.generator`` imports cleanly."""
    try:
        importlib.import_module("litestar_asyncapi.asyncapi.generator")
    except ImportError:
        return False
    return True


_SKIP_ASYNCAPI_V3 = pytest.mark.skipif(
    not _asyncapi_generator_supported(),
    reason="Requires an unreleased litestar-asyncapi release containing cofin/litestar-asyncapi#30 for Litestar 3.",
)


@dataclass
class _FakeDocsConfig:
    path: str = "/asyncapi"


@dataclass
class _FakeAsyncAPIConfig:
    docs: _FakeDocsConfig = field(default_factory=_FakeDocsConfig)


class AsyncAPIPlugin(InitPlugin):
    """Test double for duck-typed litestar-asyncapi plugin."""

    def __init__(
        self,
        doc: dict[str, Any] | None = None,
        *,
        docs_path: str = "/asyncapi",
        raise_err: bool = False,
        json_bytes: bytes | None = None,
    ) -> None:
        self.doc = doc
        self.config = _FakeAsyncAPIConfig(docs=_FakeDocsConfig(path=docs_path))
        self.raise_err = raise_err
        self.json_bytes = json_bytes

    def on_app_init(self, app_config: AppConfig) -> AppConfig:
        return app_config

    def get_asyncapi_schema(self, app: Any) -> Any:
        if self.raise_err:
            raise TypeError("Simulated plugin exception")
        return self.doc

    def get_asyncapi_json(self, app: Any) -> bytes:
        if self.json_bytes is not None:
            return self.json_bytes
        return msgspec.json.encode(self.doc or {})


def _assert_refs_resolve(doc: dict[str, Any]) -> None:
    """Verify all operation channel, message, and reply refs resolve to existing definitions."""
    channels = doc.get("channels", {})
    operations = doc.get("operations", {})

    for op_id, op in operations.items():
        channel_ref = op["channel"]["$ref"]
        assert channel_ref.startswith("#/channels/"), f"Invalid channel $ref {channel_ref} in {op_id}"
        channel_key = channel_ref[len("#/channels/") :]
        assert channel_key in channels, f"Operation {op_id} references missing channel {channel_key}"

        channel = channels[channel_key]
        messages = channel.get("messages", {})
        for msg in op.get("messages", []):
            msg_ref = msg["$ref"]
            expected_prefix = f"#/channels/{channel_key}/messages/"
            assert msg_ref.startswith(expected_prefix), f"Invalid message $ref {msg_ref} in {op_id}"
            msg_key = msg_ref[len(expected_prefix) :]
            assert msg_key in messages, (
                f"Operation {op_id} references missing message {msg_key} in channel {channel_key}"
            )

        reply = op.get("reply")
        if isinstance(reply, dict) and "$ref" not in reply:
            reply_channel_key = channel_key
            if isinstance(reply.get("channel"), dict) and "$ref" in reply["channel"]:
                reply_channel_ref = reply["channel"]["$ref"]
                assert reply_channel_ref.startswith("#/channels/"), (
                    f"Invalid reply channel $ref {reply_channel_ref} in {op_id}"
                )
                reply_channel_key = reply_channel_ref[len("#/channels/") :]
                assert reply_channel_key in channels, (
                    f"Operation {op_id} reply references missing channel {reply_channel_key}"
                )

            reply_messages = channels[reply_channel_key].get("messages", {})
            for reply_msg in reply.get("messages", []):
                reply_msg_ref = reply_msg["$ref"]
                expected_reply_prefix = f"#/channels/{reply_channel_key}/messages/"
                assert reply_msg_ref.startswith(expected_reply_prefix), (
                    f"Invalid reply message $ref {reply_msg_ref} in {op_id}"
                )
                reply_msg_key = reply_msg_ref[len(expected_reply_prefix) :]
                assert reply_msg_key in reply_messages, (
                    f"Operation {op_id} reply references missing message {reply_msg_key} in channel {reply_channel_key}"
                )


def test_find_asyncapi_plugin_returns_none_without_plugin() -> None:
    """Test find_asyncapi_plugin returns None when no AsyncAPIPlugin is registered."""
    app = Litestar(route_handlers=[])
    assert find_asyncapi_plugin(app) is None
    assert asyncapi_docs_paths(app) == ()


def test_find_asyncapi_plugin_when_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test find_asyncapi_plugin returns None when ASYNCAPI_INSTALLED is False."""
    monkeypatch.setattr("litestar_vite.codegen._asyncapi.ASYNCAPI_INSTALLED", False)
    app = Litestar(plugins=[RealAsyncAPIPlugin()])
    assert find_asyncapi_plugin(app) is None


def test_find_asyncapi_plugin_and_docs_paths_with_real_plugin() -> None:
    """Test find_asyncapi_plugin and asyncapi_docs_paths with real AsyncAPIPlugin."""
    plugin = RealAsyncAPIPlugin(config=AsyncAPIConfig(docs=DocsConfig(path="/custom-asyncapi")))
    app = Litestar(plugins=[plugin])
    assert find_asyncapi_plugin(app) is plugin
    assert asyncapi_docs_paths(app) == ("/asyncapi", "/custom-asyncapi")


def test_resolve_asyncapi_document_returns_none_without_plugin() -> None:
    """Test resolve_asyncapi_document returns None when AsyncAPIPlugin is not registered."""

    @websocket_listener("/ws/chat")
    async def chat_handler(data: str) -> str:
        return data

    @get("/sse/events", sync_to_thread=False)
    def sse_handler() -> ServerSentEvent:
        return ServerSentEvent(content="ping")

    channels_plugin = ChannelsPlugin(
        backend=MemoryChannelsBackend(), channels=["notifications"], create_ws_route_handlers=True
    )
    app = Litestar(route_handlers=[chat_handler, sse_handler], plugins=[channels_plugin])
    assert resolve_asyncapi_document(app) is None


def test_export_integration_assets_skips_asyncapi_without_plugin(tmp_path: Path) -> None:
    """Test export_integration_assets does not emit asyncapi.json when AsyncAPIPlugin is absent."""

    @get("/api/health")
    async def health_check() -> dict[str, str]:
        return {"status": "ok"}

    @websocket_listener("/ws/chat")
    async def chat_handler(data: str) -> str:
        return data

    channels_plugin = ChannelsPlugin(
        backend=MemoryChannelsBackend(), channels=["notifications"], create_ws_route_handlers=True
    )
    types_config = TypeGenConfig(output=tmp_path / "generated", generate_channels=True)
    vite_config = ViteConfig(paths=PathConfig(bundle_dir=tmp_path / "public"), types=types_config)
    app = Litestar(
        route_handlers=[health_check, chat_handler], plugins=[channels_plugin, VitePlugin(config=vite_config)]
    )

    result = export_integration_assets(app=app, config=vite_config)
    assert result.asyncapi_schema is None
    assert not (tmp_path / "generated" / "asyncapi.json").exists()


def test_export_asyncapi_noop_without_plugin(tmp_path: Path) -> None:
    """Test export_asyncapi is a no-op when AsyncAPIPlugin is not registered."""

    @websocket_listener("/ws/ping")
    def ping_handler(data: str) -> str:
        return data

    app = Litestar(route_handlers=[ping_handler])
    types_config = TypeGenConfig(output=tmp_path / "types_out")
    result = ExportResult()
    export_asyncapi(app=app, types_config=types_config, result=result)

    assert result.asyncapi_schema is None
    assert result.exported_files == []
    assert not (tmp_path / "types_out" / "asyncapi.json").exists()


@_SKIP_ASYNCAPI_V3
def test_resolve_asyncapi_document_with_real_asyncapi_plugin() -> None:
    """Test resolve_asyncapi_document normalizes schema from real litestar_asyncapi.AsyncAPIPlugin."""

    @dataclass
    class ChatInbound:
        text: str

    @dataclass
    class ChatOutbound:
        reply: str

    @websocket_listener("/ws/chat/{room_id:str}")
    def chat_handler(data: ChatInbound, room_id: FromPath[str]) -> ChatOutbound:
        return ChatOutbound(reply=data.text)

    @websocket("/ws/raw")
    async def raw_handler(socket: WebSocket) -> None:
        await socket.accept()

    channels_plugin = ChannelsPlugin(
        backend=MemoryChannelsBackend(), channels=["notifications", "alerts/{level:str}"], create_ws_route_handlers=True
    )
    asyncapi_plugin = RealAsyncAPIPlugin(
        config=AsyncAPIConfig(
            title="Realtime Test API",
            version="2.1.0",
            include_raw_websocket_routes=False,
            channels=[
                ChannelDefinition(
                    key="/sse/events",
                    address="/sse/events",
                    bindings={"http": {}},
                    operations=[
                        OperationDefinition(
                            action="send",
                            messages=[
                                MessageDefinition(
                                    name="ServerEvent", content_type="text/event-stream", payload=ChatOutbound
                                )
                            ],
                        )
                    ],
                )
            ],
        )
    )
    app = Litestar(route_handlers=[chat_handler, raw_handler], plugins=[channels_plugin, asyncapi_plugin])

    doc = resolve_asyncapi_document(app)
    assert doc is not None
    assert doc["asyncapi"] == "3.1.0"
    assert doc["info"]["title"] == "Realtime Test API"
    assert doc["info"]["version"] == "2.1.0"

    assert "ws__chat__p_room_id" in doc["channels"]
    assert "notifications" in doc["channels"]
    assert "alerts__p_level" in doc["channels"]
    assert "sse__events" in doc["channels"]

    assert doc["channels"]["ws__chat__p_room_id"]["bindings"] == {"ws": {}}
    assert doc["channels"]["sse__events"]["bindings"] == {"http": {}}
    assert doc["channels"]["notifications"]["bindings"] == {}
    assert doc["channels"]["alerts__p_level"]["bindings"] == {}

    assert any(k.endswith("ChatInbound") for k in doc["components"]["schemas"])
    assert any(k.endswith("ChatOutbound") for k in doc["components"]["schemas"])

    _assert_refs_resolve(doc)


@_SKIP_ASYNCAPI_V3
def test_export_asyncapi_pipeline_with_real_plugin(tmp_path: Path) -> None:
    """Test export_asyncapi writes asyncapi.json and detects unchanged content when AsyncAPIPlugin is registered."""

    @dataclass
    class Ping:
        msg: str

    @websocket_listener("/ws/ping")
    def ping_handler(data: Ping) -> Ping:
        return data

    app = Litestar(route_handlers=[ping_handler], plugins=[RealAsyncAPIPlugin()])
    types_config = TypeGenConfig(output=tmp_path / "types_out")

    result = ExportResult()
    export_asyncapi(app=app, types_config=types_config, result=result)

    asyncapi_file = tmp_path / "types_out" / "asyncapi.json"
    assert asyncapi_file.exists()
    assert len(result.exported_files) == 1
    assert "asyncapi" in result.exported_files[0]
    assert result.asyncapi_schema is not None
    assert "ws__ping" in result.asyncapi_schema["channels"]

    result2 = ExportResult()
    export_asyncapi(app=app, types_config=types_config, result=result2)
    assert len(result2.exported_files) == 0
    assert result2.unchanged_files == ["asyncapi.json"]


@_SKIP_ASYNCAPI_V3
def test_export_integration_assets_includes_asyncapi_with_plugin(tmp_path: Path) -> None:
    """Test export_integration_assets exports asyncapi.json when AsyncAPIPlugin is registered."""

    @get("/api/health")
    async def health_check() -> dict[str, str]:
        return {"status": "ok"}

    @dataclass
    class FeedData:
        item: str

    @websocket_listener("/ws/feed")
    def feed_handler(data: FeedData) -> FeedData:
        return data

    types_config = TypeGenConfig(output=tmp_path / "sdk", generate_channels=True)
    vite_config = ViteConfig(paths=PathConfig(bundle_dir=tmp_path / "public"), types=types_config)
    plugin = VitePlugin(config=vite_config)

    app = Litestar(route_handlers=[health_check, feed_handler], plugins=[plugin, RealAsyncAPIPlugin()])

    result = export_integration_assets(app=app, config=vite_config)

    assert result.asyncapi_schema is not None
    assert "ws__feed" in result.asyncapi_schema["channels"]
    asyncapi_file = tmp_path / "sdk" / "asyncapi.json"
    assert asyncapi_file.exists()


@_SKIP_ASYNCAPI_V3
def test_export_asyncapi_without_openapi_config_when_plugin_present(tmp_path: Path) -> None:
    """Test export_integration_assets exports asyncapi.json when openapi_config=None and AsyncAPIPlugin is present."""

    @websocket_listener("/ws/events")
    def ws_handler(data: str) -> str:
        return data

    vite_config = ViteConfig(
        paths=PathConfig(bundle_dir=tmp_path / "public"),
        types=TypeGenConfig(output=tmp_path / "types", generate_channels=True),
    )
    app = Litestar(
        route_handlers=[ws_handler], openapi_config=None, plugins=[VitePlugin(config=vite_config), RealAsyncAPIPlugin()]
    )

    result = export_integration_assets(app=app, config=vite_config)
    assert result.openapi_schema is None
    assert result.asyncapi_schema is not None
    assert (tmp_path / "types" / "asyncapi.json").exists()
    assert not (tmp_path / "types" / "openapi.json").exists()


def test_resolve_document_with_duck_typed_plugin() -> None:
    """Test resolve_asyncapi_document uses duck-typed plugin document when available."""
    raw_310_doc: dict[str, Any] = {
        "asyncapi": "3.1.0",
        "info": {"title": "Realtime Chat", "version": "1.0.0"},
        "channels": {
            "chat": {
                "address": "/chat",
                "bindings": {"ws": {}},
                "messages": {"chatMessage": {"payload": {"$ref": "#/components/schemas/ChatMessage"}}},
            }
        },
        "operations": {
            "receiveChatMessage": {
                "action": "receive",
                "channel": {"$ref": "#/channels/chat"},
                "messages": [{"$ref": "#/channels/chat/messages/chatMessage"}],
            },
            "sendChatMessage": {
                "action": "send",
                "channel": {"$ref": "#/channels/chat"},
                "messages": [{"$ref": "#/channels/chat/messages/chatMessage"}],
            },
        },
        "components": {
            "schemas": {
                "ChatMessage": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
            }
        },
    }

    plugin = AsyncAPIPlugin(doc=raw_310_doc, docs_path="/asyncapi")
    app = Litestar(plugins=[plugin])

    resolved_doc = resolve_asyncapi_document(app, title="Custom Title", version="3.0.0")
    assert resolved_doc is not None
    assert resolved_doc["asyncapi"] == "3.1.0"
    assert resolved_doc["info"]["title"] == "Custom Title"
    assert resolved_doc["info"]["version"] == "3.0.0"
    assert "chat" in resolved_doc["channels"]
    assert resolved_doc["operations"]["receiveChatMessage"]["channel"]["$ref"] == "#/channels/chat"
    assert (
        resolved_doc["operations"]["receiveChatMessage"]["messages"][0]["$ref"]
        == "#/channels/chat/messages/chatMessage"
    )
    assert resolved_doc["operations"]["sendChatMessage"]["channel"]["$ref"] == "#/channels/chat"
    assert (
        resolved_doc["operations"]["sendChatMessage"]["messages"][0]["$ref"] == "#/channels/chat/messages/chatMessage"
    )


def test_resolve_document_falls_back_to_get_asyncapi_json() -> None:
    """Test resolve_asyncapi_document falls back to get_asyncapi_json when get_asyncapi_schema returns None."""
    raw_doc: dict[str, Any] = {
        "asyncapi": "3.1.0",
        "info": {"title": "From JSON", "version": "1.0.0"},
        "channels": {"/ws/json": {"address": "/ws/json"}},
        "operations": {"recv": {"action": "receive", "channel": {"$ref": "#/channels/~1ws~1json"}}},
    }
    plugin = AsyncAPIPlugin(doc=None, json_bytes=msgspec.json.encode(raw_doc))
    app = Litestar(plugins=[plugin])

    resolved_doc = resolve_asyncapi_document(app)
    assert resolved_doc is not None
    assert "ws__json" in resolved_doc["channels"]
    assert resolved_doc["operations"]["recv"]["channel"]["$ref"] == "#/channels/ws__json"


def test_resolve_document_reports_plugin_errors() -> None:
    """Plugin errors must not silently leave stale channel contracts in place."""
    plugin = AsyncAPIPlugin(raise_err=True)
    app = Litestar(plugins=[plugin])

    with pytest.raises(ValueError, match="could not generate"):
        resolve_asyncapi_document(app)


def test_normalize_asyncapi_document_channel_collisions_and_bindings() -> None:
    """Test normalize_asyncapi_document handles colliding channel addresses across protocols."""
    raw_doc: dict[str, Any] = {
        "asyncapi": "3.0.0",
        "info": {"title": "Collision Test", "version": "1.0.0"},
        "channels": {
            "ws_feed": {"address": "/feed", "messages": {"inMsg": {"payload": {"type": "string"}}}},
            "sse_feed": {
                "address": "/feed",
                "messages": {"sseMsg": {"contentType": "text/event-stream", "payload": {"type": "string"}}},
            },
            "pub_feed": {"address": "/feed", "messages": {"pubMsg": {"contentType": "text/plain"}}},
        },
        "operations": {
            "ws_recv": {
                "action": "receive",
                "channel": {"$ref": "#/channels/ws_feed"},
                "messages": [{"$ref": "#/channels/ws_feed/messages/inMsg"}],
            },
            "sse_send": {
                "action": "send",
                "channel": {"$ref": "#/channels/sse_feed"},
                "messages": [{"$ref": "#/channels/sse_feed/messages/sseMsg"}],
            },
            "pub_send": {
                "action": "send",
                "channel": {"$ref": "#/channels/pub_feed"},
                "messages": [{"$ref": "#/channels/pub_feed/messages/pubMsg"}],
            },
        },
    }

    normalized = normalize_asyncapi_document(raw_doc)
    assert set(normalized["channels"].keys()) == {"feed", "feed_2", "feed_3"}
    assert normalized["channels"]["feed"]["bindings"] == {"ws": {}}
    assert normalized["channels"]["feed_2"]["bindings"] == {"http": {}}
    assert normalized["channels"]["feed_3"]["bindings"] == {}
    assert normalized["channels"]["feed_3"]["messages"]["pubMsg"]["payload"] == {}
    _assert_refs_resolve(normalized)


def test_missing_asyncapi_plugin_removes_stale_outputs(tmp_path: Path) -> None:
    """Removing the schema provider must invalidate previously generated contracts."""
    config = ViteConfig(types=TypeGenConfig(output=tmp_path, generate_channels=True))
    for name in ("asyncapi.json", "channels.ts"):
        (tmp_path / name).write_text("stale")
    app = Litestar(openapi_config=None)
    with pytest.warns(UserWarning, match="registered AsyncAPIPlugin"):
        export_integration_assets(app=app, config=config)
    assert not (tmp_path / "asyncapi.json").exists()
    assert not (tmp_path / "channels.ts").exists()


@_SKIP_ASYNCAPI_V3
def test_asyncapi_servers_passthrough_and_route_channel_key_parity(tmp_path: Path) -> None:
    """AsyncAPIConfig servers propagate to routes.json/routes.ts and channel_keys match asyncapi.json 1:1."""

    @websocket_listener("/ws/a/b", name="ws_nested")
    def ws_nested(data: str) -> str:
        return data

    @websocket_listener("/ws/a_b", name="ws_underscored")
    def ws_underscored(data: str) -> str:
        return data

    @websocket_listener("/ws/{room:str}/b", name="ws_room")
    def ws_room(data: str, room: FromPath[str]) -> str:
        return f"{room}:{data}"

    asyncapi_plugin = RealAsyncAPIPlugin(
        config=AsyncAPIConfig(
            servers={"realtime": Server(host="realtime.example.com:9443", protocol="wss", pathname="/edge")}
        )
    )
    vite_config = ViteConfig(
        paths=PathConfig(bundle_dir=tmp_path / "public"),
        types=TypeGenConfig(output=tmp_path / "sdk", generate_channels=True, generate_zod=False),
    )
    app = Litestar(
        route_handlers=[ws_nested, ws_underscored, ws_room], plugins=[VitePlugin(config=vite_config), asyncapi_plugin]
    )

    result = export_integration_assets(app=app, config=vite_config)
    assert result.asyncapi_schema is not None
    assert extract_ws_server_url(result.asyncapi_schema) == "wss://realtime.example.com:9443/edge"

    routes_json = generate_routes_json(
        app, openapi_schema=result.openapi_schema, asyncapi_schema=result.asyncapi_schema
    )
    assert routes_json.get("servers") == {
        "realtime": {"host": "realtime.example.com:9443", "pathname": "/edge", "protocol": "wss"}
    }

    ws_channel_keys_from_routes = {
        meta["channel_key"] for meta in routes_json["routes"].values() if meta.get("protocol") == "websocket"
    }
    ws_channel_keys_from_asyncapi = {
        key for key, ch in result.asyncapi_schema["channels"].items() if "ws" in ch.get("bindings", {})
    }
    assert ws_channel_keys_from_routes == ws_channel_keys_from_asyncapi
    assert ws_channel_keys_from_routes == {"ws__a__b", "ws__a_b", "ws__p_room__b"}


@pytest.mark.parametrize(
    ("channels", "operation", "expected_reply_channel", "expected_reply_msg"),
    [
        (
            {
                "requests": {"address": "/ws/requests", "bindings": {"ws": {}}, "messages": {"Req": {"payload": {}}}},
                "results": {"address": "/ws/results", "bindings": {"ws": {}}, "messages": {"Result": {"payload": {}}}},
            },
            {
                "action": "receive",
                "channel": {"$ref": "#/channels/requests"},
                "messages": [{"$ref": "#/channels/requests/messages/Req"}],
                "reply": {
                    "channel": {"$ref": "#/channels/results"},
                    "messages": [{"$ref": "#/channels/results/messages/Result"}],
                },
            },
            "ws__results",
            "#/channels/ws__results/messages/Result",
        ),
        (
            {
                "/ws/requests": {
                    "address": "/ws/requests",
                    "bindings": {"ws": {}},
                    "messages": {"Req": {"payload": {}}},
                },
                "/ws/results": {
                    "address": "/ws/results",
                    "bindings": {"ws": {}},
                    "messages": {"Result": {"payload": {}}},
                },
            },
            {
                "action": "receive",
                "channel": {"$ref": "#/channels/~1ws~1requests"},
                "messages": [{"$ref": "#/channels/~1ws~1requests/messages/Req"}],
                "reply": {
                    "channel": {"$ref": "#/channels/~1ws~1results"},
                    "messages": [{"$ref": "#/channels/~1ws~1results/messages/Result"}],
                },
            },
            "ws__results",
            "#/channels/ws__results/messages/Result",
        ),
        (
            {
                "requests": {
                    "address": "/ws/requests",
                    "bindings": {"ws": {}},
                    "messages": {"Req": {"payload": {}}, "Ack": {"payload": {}}},
                }
            },
            {
                "action": "receive",
                "channel": {"$ref": "#/channels/requests"},
                "messages": [{"$ref": "#/channels/requests/messages/Req"}],
                "reply": {"messages": [{"$ref": "#/channels/requests/messages/Ack"}]},
            },
            None,
            "#/channels/ws__requests/messages/Ack",
        ),
    ],
)
def test_normalize_asyncapi_document_rewrites_operation_reply_refs(
    channels: dict[str, Any], operation: dict[str, Any], expected_reply_channel: str | None, expected_reply_msg: str
) -> None:
    """Operation reply channel and message references must target re-keyed channels."""
    raw_doc: dict[str, Any] = {
        "asyncapi": "3.1.0",
        "info": {"title": "Reply Test", "version": "1.0.0"},
        "channels": channels,
        "operations": {"requestOp": operation},
    }

    normalized = normalize_asyncapi_document(raw_doc)
    reply = normalized["operations"]["requestOp"]["reply"]
    if expected_reply_channel is None:
        assert "channel" not in reply
    else:
        assert reply["channel"]["$ref"] == f"#/channels/{expected_reply_channel}"
    assert reply["messages"][0]["$ref"] == expected_reply_msg
    _assert_refs_resolve(normalized)


def test_normalize_asyncapi_document_preserves_component_reply_ref() -> None:
    """Component-level reply $ref entries must remain untouched when channels are re-keyed."""
    raw_doc: dict[str, Any] = {
        "asyncapi": "3.1.0",
        "info": {"title": "Component Reply", "version": "1.0.0"},
        "channels": {
            "requests": {"address": "/ws/requests", "bindings": {"ws": {}}, "messages": {"Req": {"payload": {}}}}
        },
        "operations": {
            "requestOp": {
                "action": "receive",
                "channel": {"$ref": "#/channels/requests"},
                "messages": [{"$ref": "#/channels/requests/messages/Req"}],
                "reply": {"$ref": "#/components/replies/StandardReply"},
            }
        },
    }

    normalized = normalize_asyncapi_document(raw_doc)
    assert normalized["operations"]["requestOp"]["reply"] == {"$ref": "#/components/replies/StandardReply"}
    _assert_refs_resolve(normalized)


@_SKIP_ASYNCAPI_V3
def test_resolve_asyncapi_document_rewrites_real_plugin_operation_reply() -> None:
    """Real AsyncAPIPlugin OperationDefinition(reply=...) exports valid re-keyed reply refs."""

    @dataclass
    class RequestMsg:
        query: str

    @dataclass
    class ResultMsg:
        answer: str

    asyncapi_plugin = RealAsyncAPIPlugin(
        config=AsyncAPIConfig(
            channels=[
                ChannelDefinition(
                    key="requests",
                    address="/ws/requests",
                    bindings={"ws": {}},
                    operations=[
                        OperationDefinition(
                            action="receive",
                            messages=[MessageDefinition(name="Request", payload=RequestMsg)],
                            reply=Reply(
                                channel=Reference(ref="#/channels/results"),
                                messages=[Reference(ref="#/channels/results/messages/Result")],
                            ),
                        )
                    ],
                ),
                ChannelDefinition(
                    key="results",
                    address="/ws/results",
                    bindings={"ws": {}},
                    operations=[
                        OperationDefinition(
                            action="send", messages=[MessageDefinition(name="Result", payload=ResultMsg)]
                        )
                    ],
                ),
            ]
        )
    )
    app = Litestar(plugins=[asyncapi_plugin])

    doc = resolve_asyncapi_document(app)
    assert doc is not None
    assert "ws__requests" in doc["channels"]
    assert "ws__results" in doc["channels"]

    reply = doc["operations"]["requests_receive"]["reply"]
    assert reply["channel"]["$ref"] == "#/channels/ws__results"
    assert reply["messages"] == [{"$ref": "#/channels/ws__results/messages/Result"}]
    _assert_refs_resolve(doc)


def test_opted_in_hidden_websocket_route_preserves_asyncapi_channel_key() -> None:
    """Opted-in hidden WebSocket routes emit openapi: false while retaining their AsyncAPI channel_key."""

    @websocket("/ws/private", name="private_ws", opt={"include_in_schema": False, "litestar_vite_route": "private_ws"})
    async def private_ws(socket: WebSocket) -> None:
        await socket.accept()

    asyncapi_plugin = AsyncAPIPlugin(
        doc={
            "asyncapi": "3.0.0",
            "info": {"title": "Test", "version": "1.0.0"},
            "channels": {"ws__private": {"address": "/ws/private", "bindings": {"ws": {}}}},
        }
    )
    app = Litestar(route_handlers=[private_ws], plugins=[asyncapi_plugin])
    rows = generate_routes_json(app)["routes"]

    assert rows["private_ws"]["openapi"] is False
    assert rows["private_ws"]["protocol"] == "websocket"
    assert rows["private_ws"]["channel_key"] == "ws__private"


def test_normalize_asyncapi_document_defaults_to_310_and_rewrites_channel_pointers() -> None:
    """Missing asyncapi defaults to 3.1.0, escapes special message tokens, and rewrites channel payload refs."""
    raw_doc: dict[str, Any] = {
        "info": {"title": "Pointer Rewrite", "version": "1.0.0"},
        "channels": {
            "/ws/requests": {
                "address": "/ws/requests",
                "bindings": {"ws": {}},
                "messages": {
                    "chat/req": {"payload": {"type": "string"}},
                    "mirrored": {"payload": {"$ref": "#/channels/~1ws~1requests/messages/chat~1req/payload"}},
                },
            }
        },
        "operations": {
            "recvReq": {
                "action": "receive",
                "channel": {"$ref": "#/channels/~1ws~1requests"},
                "messages": [{"$ref": "#/channels/~1ws~1requests/messages/chat~1req"}],
            }
        },
        "components": {
            "replies": {
                "DefaultReply": {
                    "channel": {"$ref": "#/channels/~1ws~1requests"},
                    "messages": [{"$ref": "#/channels/~1ws~1requests/messages/chat~1req"}],
                }
            }
        },
    }

    normalized = normalize_asyncapi_document(raw_doc)
    assert normalized["asyncapi"] == "3.1.0"
    assert normalized["operations"]["recvReq"]["messages"][0]["$ref"] == "#/channels/ws__requests/messages/chat~1req"
    assert (
        normalized["channels"]["ws__requests"]["messages"]["mirrored"]["payload"]["$ref"]
        == "#/channels/ws__requests/messages/chat~1req/payload"
    )
    assert normalized["components"]["replies"]["DefaultReply"]["channel"]["$ref"] == "#/channels/ws__requests"
    assert (
        normalized["components"]["replies"]["DefaultReply"]["messages"][0]["$ref"]
        == "#/channels/ws__requests/messages/chat~1req"
    )


@pytest.mark.parametrize("route_variant", ["media_type", "union_return"])
def test_missing_asyncapi_plugin_warns_for_sse_media_type_and_union_return(tmp_path: Path, route_variant: str) -> None:
    """Stale invalidation detects SSE routes declared via media_type or ServerSentEvent unions."""
    if route_variant == "media_type":

        @get("/sse/media", media_type="text/event-stream", sync_to_thread=False)
        def sse_handler() -> str:
            return ""

    else:

        @get("/sse/union", sync_to_thread=False)
        def sse_handler() -> ServerSentEvent | None:
            return None

    config = ViteConfig(types=TypeGenConfig(output=tmp_path, generate_channels=True))
    app = Litestar(route_handlers=[sse_handler], openapi_config=None)
    with pytest.warns(UserWarning, match="registered AsyncAPIPlugin"):
        export_integration_assets(app=app, config=config)


def test_export_asyncapi_uses_app_type_encoders_when_serializer_omitted(tmp_path: Path) -> None:
    """Direct export_asyncapi calls inherit app.type_encoders when no custom serializer is passed."""

    class _CustomToken:
        def __init__(self, value: str) -> None:
            self.value = value

    plugin = AsyncAPIPlugin(
        doc={
            "asyncapi": "3.1.0",
            "info": {"title": "Custom Encoder", "version": "1.0.0"},
            "channels": {
                "ws_custom": {"address": "/ws/custom", "bindings": {"ws": {}}, "x-custom": _CustomToken("encoded-ok")}
            },
        }
    )
    app = Litestar(plugins=[plugin], type_encoders={_CustomToken: lambda token: token.value})
    types_config = TypeGenConfig(output=tmp_path / "sdk")
    result = ExportResult()

    export_asyncapi(app=app, types_config=types_config, result=result)

    written = msgspec.json.decode((tmp_path / "sdk" / "asyncapi.json").read_bytes())
    assert written["channels"]["ws__custom"]["x-custom"] == "encoded-ok"
