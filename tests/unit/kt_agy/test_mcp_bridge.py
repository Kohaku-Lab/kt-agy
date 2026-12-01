"""A real MCP stdio client talking to the bridge process, which talks to KT."""

import base64
import sys
from contextlib import asynccontextmanager

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from kt_agy.channel.server import ChannelServer
from kt_agy.launch import bootstrap
from kt_agy.mcp_bridge.config import (
    bridge_argv,
    bridge_config_entry,
    bridge_session_server,
)
from kt_agy.mcp_bridge.host import (
    FunctionToolHost,
    ImagePart,
    TextPart,
    ToolResult,
    ToolSpec,
)

SCHEMA = {
    "type": "object",
    "properties": {"city": {"type": "string"}},
    "required": ["city"],
}


@asynccontextmanager
async def bridge_session(channel_file, scope="default"):
    command, args = bridge_argv(channel_file, scope)
    params = StdioServerParameters(command=command, args=args)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


def make_host() -> FunctionToolHost:
    host = FunctionToolHost()

    async def weather(args):
        return ToolResult.text(f"{args['city']}: 17C")

    async def snapshot(_args):
        return ToolResult(
            [TextPart("frame"), ImagePart.from_bytes(b"\x89PNG", "image/png")]
        )

    async def refuse(_args):
        return ToolResult.text("not allowed here", is_error=True)

    host.add(ToolSpec("weather", "Current weather for a city.", SCHEMA), weather)
    host.add(ToolSpec("snapshot", "Take a picture."), snapshot)
    host.add(ToolSpec("refuse", "Always fails."), refuse)
    return host


async def test_bridge_lists_and_calls_kt_tools(tmp_path):
    host = make_host()
    async with ChannelServer(
        tmp_path / "c.json", tool_hosts={"default": host}
    ) as server:
        async with bridge_session(server.info_path) as session:
            listed = await session.list_tools()
            assert [t.name for t in listed.tools] == ["weather", "snapshot", "refuse"]
            assert listed.tools[0].description == "Current weather for a city."
            assert listed.tools[0].inputSchema == SCHEMA

            text = await session.call_tool("weather", {"city": "Kyoto"})
            assert text.isError is False
            assert [c.text for c in text.content] == ["Kyoto: 17C"]

            image = await session.call_tool("snapshot", {})
            assert [c.type for c in image.content] == ["text", "image"]
            assert base64.b64decode(image.content[1].data) == b"\x89PNG"
            assert image.content[1].mimeType == "image/png"

            error = await session.call_tool("refuse", {})
            assert error.isError is True
            assert error.content[0].text == "not allowed here"

            host.remove("refuse")
            relisted = await session.list_tools()
            assert [t.name for t in relisted.tools] == ["weather", "snapshot"]


async def test_bridge_serves_the_requested_scope(tmp_path):
    sub = FunctionToolHost()

    async def ping(_args):
        return ToolResult.text("pong")

    sub.add(ToolSpec("ping", "Ping."), ping)
    hosts = {"default": make_host(), "researcher": sub}
    async with ChannelServer(tmp_path / "c.json", tool_hosts=hosts) as server:
        async with bridge_session(server.info_path, "researcher") as session:
            assert [t.name for t in (await session.list_tools()).tools] == ["ping"]
            assert (await session.call_tool("ping", {})).content[0].text == "pong"


async def test_bridge_reports_unreachable_kt_as_tool_error(tmp_path):
    host = make_host()
    server = ChannelServer(tmp_path / "c.json", tool_hosts={"default": host})
    await server.start()
    async with bridge_session(server.info_path) as session:
        await session.list_tools()
        await server.close()
        result = await session.call_tool("weather", {"city": "Kyoto"})
        assert result.isError is True
        assert "KohakuTerrarium is not reachable" in result.content[0].text


async def test_bridge_reconnects_after_kt_restarts(tmp_path):
    host = make_host()
    first = ChannelServer(tmp_path / "c.json", tool_hosts={"default": host})
    await first.start()
    async with bridge_session(first.info_path) as session:
        await session.list_tools()
        await first.close()
        async with ChannelServer(tmp_path / "c.json", tool_hosts={"default": host}):
            result = await session.call_tool("weather", {"city": "Oslo"})
            assert result.content[0].text == "Oslo: 17C"


def test_launch_entries(tmp_path):
    channel = tmp_path / "c.json"
    command, args = bridge_argv(channel, "sub", "kt")
    assert command == sys.executable
    assert args[:2] == ["-c", bootstrap("kt_agy.mcp_bridge.server")]
    assert args[2:] == [
        "--channel",
        str(channel),
        "--scope",
        "sub",
        "--name",
        "kt",
    ]
    session_entry = bridge_session_server(channel, python="/py")
    assert session_entry["name"] == "kt"
    assert session_entry["command"] == "/py"
    assert session_entry["env"] == [{"name": "KT_AGY_CHANNEL", "value": str(channel)}]
    config = bridge_config_entry(channel, eager_tools=["weather"], timeout_seconds=600)
    assert config["tools"] == {"weather": {"eager": True}}
    assert config["timeoutSeconds"] == 600
    assert config["env"] == {"KT_AGY_CHANNEL": str(channel)}
    assert "tools" not in bridge_config_entry(channel)
