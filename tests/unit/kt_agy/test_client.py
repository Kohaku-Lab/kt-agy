"""AcpClient against the scripted fake agy process."""

import asyncio
import os

import pytest

from kt_agy.acp import events as ev
from kt_agy.acp.client import AcpClient, stdio_mcp_server, system_prompt_meta
from kt_agy.acp.content import image_block, resource_block, text_block
from kt_agy.acp.permissions import PermissionOutcome, allow_once
from kt_agy.acp.process import AgyLaunch
from kt_agy.errors import (
    AcpAuthRequired,
    AcpCapabilityError,
    AcpConnectionClosed,
    AcpProtocolError,
    AgyVersionError,
)


def make_client(fake_agy, tmp_path, **kwargs) -> AcpClient:
    launch = AgyLaunch(binary=str(fake_agy.binary), cwd=tmp_path)
    return AcpClient(launch, pid_dir=tmp_path / "pids", **kwargs)


async def collect(session, content) -> list[ev.SessionEvent]:
    return [event async for event in session.stream(content)]


async def test_initialize_reports_capabilities_and_declines_fs_terminal(
    fake_agy, tmp_path
):
    async with make_client(fake_agy, tmp_path) as client:
        assert client.prompt_capabilities == {
            "image": True,
            "audio": False,
            "embeddedContext": True,
        }
        assert client.agent_meta["antigravity"]["systemPrompt"]["append"] is True
        assert client.auth_methods[0]["id"] == "oauth-personal"
        assert (tmp_path / "pids" / f"{client.process.pid}.json").exists()
    sent = fake_agy.received("initialize")[0]["params"]
    assert sent["protocolVersion"] == 1
    assert sent["clientCapabilities"] == {
        "fs": {"readTextFile": False, "writeTextFile": False},
        "terminal": False,
    }
    assert list((tmp_path / "pids").glob("*.json")) == []


async def test_new_session_sends_cwd_mcp_servers_and_prompt_append(fake_agy, tmp_path):
    bridge = stdio_mcp_server("kt", "/py", ["-m", "x"], {"A": "1"})
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(
            tmp_path,
            [bridge],
            system_prompt_append="Be Kohaku.",
            additional_directories=[tmp_path / "extra"],
            meta={"other": {"k": 1}},
        )
        assert session.session_id == "s-1"
        assert session.option_value("model") == "gemini-4-neon"
        assert session.option_values("thought_level") == ["low", "high", "xhigh"]
        assert session.meta["antigravity"]["tier"]["id"] == "fake"
    params = fake_agy.received("session/new")[0]["params"]
    assert params["cwd"] == str(tmp_path)
    assert params["mcpServers"] == [
        {
            "name": "kt",
            "command": "/py",
            "args": ["-m", "x"],
            "env": [{"name": "A", "value": "1"}],
        }
    ]
    assert params["additionalDirectories"] == [str(tmp_path / "extra")]
    assert params["_meta"] == {
        "other": {"k": 1},
        **system_prompt_meta("Be Kohaku."),
    }


async def test_set_config_option_updates_session_and_emits_update(fake_agy, tmp_path):
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(tmp_path)
        await session.set_config_option("model", "gemini-4-hydrogen")
        assert session.option_value("model") == "gemini-4-hydrogen"
        await asyncio.sleep(0.05)
        kinds = [type(e) for e in session.drain()]
        assert ev.ConfigOptionUpdate in kinds
        assert ev.AvailableCommandsUpdate in kinds


async def test_stream_yields_thoughts_text_usage_then_turn_end(fake_agy, tmp_path):
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(tmp_path)
        session.drain()
        events = await collect(session, "echo hello world")
    texts = [e.text for e in events if isinstance(e, ev.AgentMessageChunk)]
    assert texts == ["hello world", " [text]"]
    assert [e.text for e in events if isinstance(e, ev.AgentThoughtChunk)] == [
        "thinking..."
    ]
    usage = [e for e in events if isinstance(e, ev.UsageUpdate)]
    assert (usage[-1].used, usage[-1].size) == (42, 1048576)
    end = events[-1]
    assert isinstance(end, ev.TurnEnded)
    assert end.stop_reason == "end_turn"
    assert end.usage == {
        "inputTokens": 40,
        "outputTokens": 2,
        "cachedReadTokens": 5,
        "cachedWriteTokens": 0,
        "thoughtTokens": 3,
        "totalTokens": 47,
    }


async def test_image_and_resource_prompt_content_is_sent(fake_agy, tmp_path):
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(tmp_path)
        blocks = [
            text_block("echo look"),
            image_block(b"\x89PNG", "image/png"),
            resource_block("file:///a.txt", text="alpha"),
        ]
        events = await collect(session, blocks)
    assert " [image,resource,text]" in [
        e.text for e in events if isinstance(e, ev.AgentMessageChunk)
    ]
    sent = fake_agy.received("session/prompt")[0]["params"]["prompt"]
    assert sent[1] == {"type": "image", "data": "iVBORw==", "mimeType": "image/png"}
    assert sent[2]["resource"] == {"uri": "file:///a.txt", "text": "alpha"}


async def test_audio_prompt_is_refused_before_sending(fake_agy, tmp_path):
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(tmp_path)
        with pytest.raises(AcpCapabilityError):
            await session.prompt(
                [{"type": "audio", "data": "", "mimeType": "audio/wav"}]
            )
    assert fake_agy.received("session/prompt") == []


async def test_permission_request_defaults_to_reject(fake_agy, tmp_path):
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(tmp_path)
        events = await collect(session, "perm")
    texts = "".join(e.text for e in events if isinstance(e, ev.AgentMessageChunk))
    assert texts == '{"optionId": "deny", "outcome": "selected"}'


async def test_permission_handler_answer_reaches_agy(fake_agy, tmp_path):
    seen = []

    async def handler(request):
        seen.append(request)
        return await allow_once(request)

    async with make_client(fake_agy, tmp_path, permission_handler=handler) as client:
        session = await client.new_session(tmp_path)
        events = await collect(session, "perm")
    assert seen[0].tool_call_id == "c1"
    assert [o.kind for o in seen[0].options] == ["allow_once", "reject_once"]
    texts = "".join(e.text for e in events if isinstance(e, ev.AgentMessageChunk))
    assert texts == '{"optionId": "allow", "outcome": "selected"}'


async def test_cancelled_permission_outcome(fake_agy, tmp_path):
    async def handler(_request):
        return PermissionOutcome(None)

    async with make_client(fake_agy, tmp_path, permission_handler=handler) as client:
        session = await client.new_session(tmp_path)
        events = await collect(session, "perm")
    texts = "".join(e.text for e in events if isinstance(e, ev.AgentMessageChunk))
    assert texts == '{"outcome": "cancelled"}'


async def test_fs_requests_are_refused_with_method_not_found(fake_agy, tmp_path):
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(tmp_path)
        events = await collect(session, "fs")
    assert [e.text for e in events if isinstance(e, ev.AgentMessageChunk)] == ["-32601"]


async def test_cancel_ends_the_turn_with_cancelled(fake_agy, tmp_path):
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(tmp_path)
        task = asyncio.create_task(session.prompt("wait"))
        while True:
            event = await session.next_event(timeout=5)
            if isinstance(event, ev.ToolCall):
                break
        await session.cancel()
        end = await asyncio.wait_for(task, 5)
    assert end.stop_reason == "cancelled"
    assert fake_agy.received("session/cancel")[0]["params"] == {"sessionId": "s-1"}


async def test_junk_lines_and_unknown_updates_do_not_break_the_stream(
    fake_agy, tmp_path
):
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(tmp_path)
        events = await collect(session, "junk")
    unknown = [e for e in events if isinstance(e, ev.UnknownUpdate)]
    assert unknown[0].kind == "mystery_update"
    assert "survived" in [e.text for e in events if isinstance(e, ev.AgentMessageChunk)]


async def test_load_replays_history_and_resume_does_not(fake_agy, tmp_path):
    async with make_client(fake_agy, tmp_path) as client:
        loaded = await client.load_session("old-1", tmp_path, system_prompt_append="P")
        replay = loaded.drain()
        assert [type(e) for e in replay] == [ev.UserMessageChunk, ev.AgentMessageChunk]
        assert replay[0].text == "earlier question"
        resumed = await client.resume_session("old-2", tmp_path)
        assert resumed.drain() == []
        assert resumed.option_value("model") == "gemini-4-neon"
        listed = await client.list_sessions(tmp_path)
        assert listed["sessions"][0]["cwd"] == str(tmp_path)
        await loaded.close()
        assert client.session("old-1") is None
    load_params = fake_agy.received("session/load")[0]["params"]
    assert load_params["sessionId"] == "old-1"
    assert load_params["_meta"] == system_prompt_meta("P")
    assert fake_agy.received("session/close")[0]["params"] == {"sessionId": "old-1"}


async def test_steering_prompt_runs_alongside_the_first(fake_agy, tmp_path):
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(tmp_path)
        first = asyncio.create_task(session.prompt("steer"))
        second = asyncio.create_task(session.prompt("echo more"))
        results = await asyncio.gather(first, second)
    assert [r.stop_reason for r in results] == ["end_turn", "end_turn"]
    assert len(fake_agy.received("session/prompt")) == 2


@pytest.mark.parametrize(
    ("version", "command"), [("1.5.27", "agy acp --login"), ("1.5.28", "agy login")]
)
async def test_without_a_login_the_command_of_this_agy_is_named(
    fake_agy, tmp_path, version, command
):
    fake_agy.version(version)
    async with make_client(fake_agy, tmp_path) as client:
        with pytest.raises(AcpAuthRequired) as info:
            await client.new_session(tmp_path.__class__("/needs-auth"))
    assert info.value.refusal == {"kind": "sign_in", "command": command}
    assert f"`{command}`" in str(info.value)


async def test_process_exit_mid_turn_fails_the_prompt(fake_agy, tmp_path):
    async with make_client(fake_agy, tmp_path) as client:
        session = await client.new_session(tmp_path)
        with pytest.raises(AcpConnectionClosed):
            await asyncio.wait_for(session.prompt("crash"), 10)
        assert client.connection.is_closed
        with pytest.raises(AcpConnectionClosed):
            await session.prompt("echo again")


async def test_old_agy_is_refused_before_starting(fake_agy, tmp_path):
    fake_agy.version("1.4.9")
    client = make_client(fake_agy, tmp_path)
    with pytest.raises(AgyVersionError) as info:
        await client.start()
    assert "agy 1.4.9 is too old" in str(info.value)
    assert ">= 1.5.0" in str(info.value)
    assert client.process.proc is None


async def test_wrong_protocol_version_is_refused_and_process_stopped(
    fake_agy, tmp_path
):
    fake_agy.mode("badproto")
    client = make_client(fake_agy, tmp_path)
    with pytest.raises(AcpProtocolError):
        await client.start()
    assert not client.process.running


@pytest.mark.skipif(os.name == "nt", reason="the stand-in outlives its shell")
async def test_close_kills_a_process_that_ignores_eof_and_sigterm(fake_agy, tmp_path):
    fake_agy.mode("hang")
    client = make_client(fake_agy, tmp_path)
    await client.start()
    code = await asyncio.wait_for(client.process.close(timeout=0.5), 10)
    await client.close()
    assert code is not None and code < 0
    assert not client.process.running
