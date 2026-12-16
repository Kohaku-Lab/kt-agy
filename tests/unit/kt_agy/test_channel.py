"""ChannelServer and ChannelClient over real loopback TCP."""

import asyncio
import json
import os
import socket
import stat

import pytest

from kt_agy.channel import client as client_mod
from kt_agy.channel.client import ChannelClient
from kt_agy.channel.protocol import ChannelInfo, channel_path, read_info, write_info
from kt_agy.channel.server import ChannelServer
from kt_agy.errors import BridgeAuthError, BridgeError
from kt_agy.mcp_bridge.host import (
    FunctionToolHost,
    ImagePart,
    TextPart,
    ToolResult,
    ToolSpec,
)
from kt_agy.workspace.hook_host import HookDecision

SCHEMA = {"type": "object", "properties": {"city": {"type": "string"}}}


class RecordingHooks:
    def __init__(self):
        self.calls = []
        self.events = []

    async def pre_tool_use(self, call):
        self.calls.append(call)
        if call.tool_name == "run_command":
            return HookDecision("deny", reason="no shell")
        return HookDecision("allow", overwrite={"city": "Oslo"})

    async def on_event(self, event, payload):
        self.events.append((event, payload))
        return {"decision": "stop"}


@pytest.fixture
async def served(tmp_path):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def weather(args):
        return ToolResult(
            [TextPart(f"{args['city']}: 17C"), ImagePart("QUJD", "image/png")]
        )

    async def slow(_args):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return ToolResult.text("late")

    async def broken(_args):
        raise RuntimeError("tool exploded")

    host = FunctionToolHost()
    host.add(ToolSpec("weather", "Weather.", SCHEMA), weather)
    host.add(ToolSpec("slow", "Slow."), slow)
    host.add(ToolSpec("broken", "Broken."), broken)
    sub = FunctionToolHost()
    sub.add(ToolSpec("only_sub", "Sub tool."), weather)
    hooks = RecordingHooks()
    server = ChannelServer(
        tmp_path / "kt" / "channel.json",
        tool_hosts={"default": host, "sub": sub},
        hook_host=hooks,
    )
    await server.start()
    yield server, hooks, started, cancelled
    await server.close()


async def test_connection_file_is_private_and_removed_on_close(tmp_path):
    server = ChannelServer(tmp_path / "c.json")
    info = await server.start()
    assert read_info(tmp_path / "c.json") == info
    assert info.host == "127.0.0.1"
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / "c.json").stat().st_mode) == 0o600
    await server.close()
    assert not (tmp_path / "c.json").exists()


async def test_wrong_token_is_refused(served):
    server, *_ = served
    bad = ChannelInfo(server.info.host, server.info.port, "wrong")
    with pytest.raises(BridgeAuthError):
        await ChannelClient.connect(bad, "bridge")


async def test_tools_by_scope_with_text_and_image_results(served):
    server, *_ = served
    client = await ChannelClient.connect_file(server.info_path, "bridge")
    listed = await client.request("tools/list", {})
    assert [t["name"] for t in listed["tools"]] == ["weather", "slow", "broken"]
    assert listed["tools"][0]["inputSchema"] == SCHEMA
    sub = await client.request("tools/list", {"scope": "sub"})
    assert [t["name"] for t in sub["tools"]] == ["only_sub"]
    result = await client.request(
        "tools/call", {"name": "weather", "arguments": {"city": "Kyoto"}}
    )
    assert result == {
        "content": [
            {"type": "text", "text": "Kyoto: 17C"},
            {"type": "image", "data": "QUJD", "mimeType": "image/png"},
        ],
        "isError": False,
    }
    failed = await client.request("tools/call", {"name": "broken", "arguments": {}})
    assert failed["isError"] is True
    assert "tool exploded" in failed["content"][0]["text"]
    missing = await client.request("tools/call", {"name": "nope"})
    assert missing["isError"] is True
    with pytest.raises(BridgeError, match="scope 'ghost'"):
        await client.request("tools/list", {"scope": "ghost"})
    with pytest.raises(BridgeError, match="Unknown channel method"):
        await client.request("tools/explode", {})
    await client.close()


async def test_cancelling_a_call_cancels_the_kt_tool(served):
    server, _, started, cancelled = served
    client = await ChannelClient.connect_file(server.info_path, "bridge")
    task = asyncio.create_task(client.request("tools/call", {"name": "slow"}))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    await asyncio.wait_for(cancelled.wait(), 5)
    assert await client.request("tools/list", {})
    await client.close()


async def test_dropped_connection_cancels_its_running_tools(served):
    server, _, started, cancelled = served
    client = await ChannelClient.connect_file(server.info_path, "bridge")
    task = asyncio.create_task(client.request("tools/call", {"name": "slow"}))
    await asyncio.wait_for(started.wait(), 5)
    await client.close()
    await asyncio.wait_for(cancelled.wait(), 5)
    with pytest.raises(BridgeError):
        await task


async def test_hook_events(served):
    server, hooks, *_ = served
    client = await ChannelClient.connect_file(server.info_path, "hook")
    payload = {
        "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": "ls"}},
        "conversationId": "conv",
        "hookEventName": "PreToolUse",
    }
    deny = await client.request(
        "hook/event", {"event": "PreToolUse", "payload": payload}
    )
    assert deny == {"decision": "deny", "reason": "no shell"}
    call = hooks.calls[0]
    assert (call.tool_name, call.args, call.call_id, call.conversation_id) == (
        "run_command",
        {"CommandLine": "ls"},
        "t1",
        "conv",
    )
    payload["toolCall"]["name"] = "mcp_kt_weather"
    allow = await client.request(
        "hook/event", {"event": "PreToolUse", "payload": payload}
    )
    assert allow == {"decision": "allow", "overwrite": {"city": "Oslo"}}
    stop = await client.request(
        "hook/event", {"event": "Stop", "payload": {"fullyIdle": True}}
    )
    assert stop == {"decision": "stop"}
    assert hooks.events == [("Stop", {"fullyIdle": True})]
    await client.close()


async def test_hooks_without_a_host_error(tmp_path):
    async with ChannelServer(tmp_path / "c.json") as server:
        client = await ChannelClient.connect_file(server.info_path, "hook")
        with pytest.raises(BridgeError, match="No KT hook host"):
            await client.request("hook/event", {"event": "PreToolUse", "payload": {}})
        await client.close()


def test_channel_path_and_bad_file(tmp_path, monkeypatch):
    monkeypatch.delenv("KT_AGY_CHANNEL", raising=False)
    with pytest.raises(BridgeError):
        channel_path(None)
    monkeypatch.setenv("KT_AGY_CHANNEL", str(tmp_path / "x.json"))
    assert channel_path(None) == tmp_path / "x.json"
    assert channel_path("/explicit") == tmp_path.__class__("/explicit")
    (tmp_path / "bad.json").write_text(json.dumps({"host": "h"}))
    with pytest.raises(BridgeError):
        read_info(tmp_path / "bad.json")
    write_info(tmp_path / "deep" / "ok.json", ChannelInfo("h", 1, "t"))
    assert read_info(tmp_path / "deep" / "ok.json") == ChannelInfo("h", 1, "t")


def closed_port() -> int:
    """A loopback port nothing listens on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_unreachable_channel(tmp_path):
    write_info(tmp_path / "c.json", ChannelInfo("127.0.0.1", closed_port(), "t"))
    with pytest.raises(BridgeError, match="not reachable"):
        await ChannelClient.connect_file(tmp_path / "c.json", "bridge")


async def test_a_silent_endpoint_times_out(tmp_path, monkeypatch):
    async def never(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(client_mod.asyncio, "open_connection", never)
    monkeypatch.setattr(client_mod, "CONNECT_TIMEOUT", 0.05)
    with pytest.raises(BridgeError, match="no answer in 0.05s"):
        await ChannelClient.connect(ChannelInfo("127.0.0.1", 9, "t"), "hook")
