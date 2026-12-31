"""Contract tests against the real, signed-in ``agy`` (probes a-k, journey l).

Opt in with ``KT_AGY_LIVE=1``. They send a few short prompts with
``gemini-helium`` at thought level ``low`` and are the alarm for agy
behaviour changes kt-agy relies on. Each test uses its own KT-owned agy home
(``--gemini-dir``), so nothing is written to ``~/.gemini``. Journey ``l``
runs a real ``AgyCreature`` inside a KT ``Terrarium``.
"""

import asyncio
import json
import os
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

from kohakuterrarium.core.channel import ChannelMessage
from kohakuterrarium.core.config.types import AgentConfig, InputConfig, OutputConfig
from kohakuterrarium.terrarium.engine.engine import Terrarium

from kt_agy.acp import events as ev
from kt_agy.acp.client import AcpClient
from kt_agy.acp.permissions import PermissionOutcome, allow_once
from kt_agy.acp.process import AgyLaunch, find_agy
from kt_agy.channel.server import ChannelServer
from kt_agy.creature import AgyCreature
from kt_agy.mcp_bridge.config import bridge_config_entry, bridge_session_server
from kt_agy.mcp_bridge.host import (
    FunctionToolHost,
    ImagePart,
    TextPart,
    ToolResult,
    ToolSpec,
)
from kt_agy.quota import read_quota
from kt_agy.workspace import AgentSpec, AgyHome, HookDecision, render_hooks

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("KT_AGY_LIVE") != "1", reason="set KT_AGY_LIVE=1"
    ),
]

MODEL = os.environ.get("KT_AGY_LIVE_MODEL", "gemini-helium")
EMPTY = {"type": "object", "properties": {}}
CITY = {"type": "object", "properties": {"city": {"type": "string"}}}


def png(rgb: tuple[int, int, int]) -> bytes:
    raw = b"".join(b"\x00" + bytes(rgb) * 16 for _ in range(16))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


class Rig:
    """One agy home, workspace and (optionally) KT channel for a test."""

    def __init__(self, tmp_path: Path):
        self.ws = tmp_path / "ws"
        self.ws.mkdir()
        self.home = AgyHome(tmp_path / "home").prepare()
        self.host = FunctionToolHost()
        self.permissions: list = []

    async def permission(self, request):
        self.permissions.append(request)
        return await allow_once(request)

    def client(self, **launch) -> AcpClient:
        options = {**self.home.launch_options(), "disable_telemetry": True, **launch}
        return AcpClient(
            AgyLaunch(binary=find_agy(), cwd=self.ws, **options),
            pid_dir=self.home.pid_dir,
            permission_handler=self.permission,
        )

    async def session(self, client, bridge: bool = False, **kwargs):
        servers = [bridge_session_server(self.home.channel_file)] if bridge else []
        session = await client.new_session(self.ws, servers, **kwargs)
        await session.set_config_option("model", MODEL)
        await session.set_config_option("thought_level", "low")
        return session


async def run(session, prompt) -> tuple[str, list[ev.SessionEvent]]:
    events = [e async for e in session.stream(prompt)]
    text = "".join(e.text for e in events if isinstance(e, ev.AgentMessageChunk))
    return text, events


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


async def test_a_simple_prompt_streams_and_reports_usage(rig):
    async with rig.client() as client:
        assert client.agent_meta["antigravity"]["systemPrompt"]["append"] is True
        session = await rig.session(client)
        assert session.meta["antigravity"]["tier"]["name"]
        text, events = await run(session, "Reply with exactly the word PONG.")
    assert "PONG" in text
    end = events[-1]
    assert end.stop_reason == "end_turn"
    assert {"inputTokens", "outputTokens", "totalTokens"} <= set(end.usage)
    usage = [e for e in events if isinstance(e, ev.UsageUpdate)]
    assert usage and usage[-1].size and usage[-1].used


async def test_b_kt_tools_through_the_bridge_with_images(rig):
    calls = []

    async def weather(args):
        calls.append(("weather", args))
        return ToolResult.text(f"{args.get('city')}: light rain, code word ZEBRA-42.")

    async def snapshot(args):
        calls.append(("snapshot", args))
        return ToolResult(
            [TextPart("Camera frame."), ImagePart.from_bytes(png((255, 0, 0)))]
        )

    rig.host.add(ToolSpec("weather", "Current weather for a city.", CITY), weather)
    rig.host.add(
        ToolSpec("snapshot", "Take a picture with the room camera.", EMPTY), snapshot
    )
    async with ChannelServer(rig.home.channel_file, tool_hosts={"default": rig.host}):
        async with rig.client() as client:
            session = await rig.session(client, bridge=True)
            text, events = await run(
                session,
                "Call the weather tool for Kyoto, then the snapshot tool. Reply with the "
                "code word and the main colour of the image, nothing else.",
            )
    names = {e.raw.get("name") for e in events if isinstance(e, ev.ToolCall)}
    assert {"mcp_kt_weather", "mcp_kt_snapshot"} <= names
    assert ("weather", {"city": "Kyoto"}) in calls
    assert "ZEBRA-42" in text and "red" in text.lower()
    assert {p.tool_call.get("name") for p in rig.permissions} >= {"mcp_kt_weather"}


async def test_c_system_prompt_append(rig):
    async with rig.client() as client:
        session = await rig.session(
            client, system_prompt_append="The secret code word is BLUEBIRD-7."
        )
        text, _ = await run(session, "What is the secret code word? Only the word.")
    assert "BLUEBIRD-7" in text


async def test_d_custom_agent_replaces_prompt_and_restricts_tools(rig):
    weather_calls = []

    async def weather(args):
        weather_calls.append(args)
        return ToolResult.text("sunny")

    rig.host.add(ToolSpec("weather", "Weather for a city.", CITY), weather)
    entry = bridge_config_entry(rig.home.channel_file, eager_tools=["weather"])
    rig.home.write_agent(
        AgentSpec(
            "kt-probe",
            "KT probe agent",
            "You are PROBE-AGENT. Begin every reply with 'PROBE:'.",
            extra={"mcpServers": [{"name": "kt", **entry}]},
        )
    )
    async with ChannelServer(rig.home.channel_file, tool_hosts={"default": rig.host}):
        async with rig.client(agent="kt-probe") as client:
            session = await rig.session(client, bridge=True)
            text, events = await run(
                session, "Call the weather tool for Oslo and quote the result."
            )
    assert text.lstrip().startswith("PROBE:")
    assert "mcp_kt_weather" in {
        e.raw.get("name") for e in events if isinstance(e, ev.ToolCall)
    }
    assert weather_calls == [{"city": "Oslo"}]
    assert events[-1].usage["inputTokens"] < 9000


async def test_d_mcp_tool_in_allow_list_fails_as_message_text(rig):
    rig.home.write_agent(AgentSpec("kt-bad", "d", "p", tools=["read_file", "mcp_kt_x"]))
    async with rig.client(agent="kt-bad") as client:
        session = await rig.session(client)
        text, events = await run(session, "hi")
    assert "not found in registry" in text
    assert events[-1].stop_reason == "end_turn"


async def test_f_second_prompt_steers_the_running_turn(rig):
    started = asyncio.Event()

    async def slow(_args):
        started.set()
        await asyncio.sleep(6)
        return ToolResult.text("value 314")

    rig.host.add(ToolSpec("slow_task", "Runs a slow computation.", EMPTY), slow)
    async with ChannelServer(rig.home.channel_file, tool_hosts={"default": rig.host}):
        async with rig.client() as client:
            session = await rig.session(client, bridge=True)
            first = asyncio.create_task(
                session.prompt("Call slow_task once, then give its value.")
            )
            await asyncio.wait_for(started.wait(), 60)
            second = asyncio.create_task(
                session.prompt("Also end your answer with the word KIWI.")
            )
            first_end = await asyncio.wait_for(first, 5)
            assert not second.done()
            second_end = await asyncio.wait_for(second, 120)
            text = "".join(
                e.text for e in session.drain() if isinstance(e, ev.AgentMessageChunk)
            )
    assert first_end.stop_reason == "end_turn"
    assert second_end.stop_reason == "end_turn"
    assert "314" in text and "KIWI" in text


async def test_g_cancel_mid_tool_cancels_the_kt_tool(rig):
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def slow(_args):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return ToolResult.text("late")

    rig.host.add(ToolSpec("slow_task", "Runs a slow computation.", EMPTY), slow)
    async with ChannelServer(rig.home.channel_file, tool_hosts={"default": rig.host}):
        async with rig.client() as client:
            session = await rig.session(client, bridge=True)
            turn = asyncio.create_task(session.prompt("Call slow_task once."))
            await asyncio.wait_for(started.wait(), 60)
            await session.cancel()
            end = await asyncio.wait_for(turn, 10)
            await asyncio.wait_for(cancelled.wait(), 10)
    assert end.stop_reason == "cancelled"


async def test_h_load_replays_and_resume_does_not(rig):
    async with rig.client() as client:
        session = await rig.session(client)
        await run(session, "Remember the word MANGO. Reply only OK.")
        session_id = session.session_id
        await session.close()
    async with rig.client() as client:
        listed = await client.list_sessions(rig.ws)
        assert session_id in [s["sessionId"] for s in listed["sessions"]]
        loaded = await client.load_session(session_id, rig.ws)
        replay = loaded.drain()
        assert "MANGO" in "".join(
            e.text for e in replay if isinstance(e, ev.UserMessageChunk)
        )
        assert loaded.option_value("model") != MODEL
        await loaded.close()
    async with rig.client() as client:
        resumed = await client.resume_session(session_id, rig.ws)
        await asyncio.sleep(0.5)
        replay = resumed.drain()
        assert not [
            e
            for e in replay
            if isinstance(e, (ev.UserMessageChunk, ev.AgentMessageChunk))
        ]
        await resumed.set_config_option("model", MODEL)
        await resumed.set_config_option("thought_level", "low")
        text, _ = await run(resumed, "Which word did I ask you to remember? One word.")
    assert "mango" in text.lower()


async def test_i_rejecting_a_permission_ends_the_turn(rig):
    async def deny(request):
        rig.permissions.append(request)
        return PermissionOutcome(request.first(("reject_once",)).option_id)

    rig.permission = deny
    async with rig.client() as client:
        session = await rig.session(client)
        _, events = await run(
            session, "Create note.txt containing 'hi' with your file tool. Do not ask."
        )
    assert [p.tool_call.get("name") for p in rig.permissions] == ["write_file"]
    assert [o.option_id for o in rig.permissions[0].options] == ["allow", "deny"]
    failed = [
        e for e in events if isinstance(e, ev.ToolCallUpdate) and e.status == "failed"
    ]
    assert "user denied permission" in str(failed[-1].raw_output)
    assert events[-1].stop_reason == "end_turn"
    assert not (rig.ws / "note.txt").exists()


async def test_j_pre_tool_use_hook_deny_and_overwrite(rig):
    seen = []

    class Policy:
        async def pre_tool_use(self, call):
            seen.append(call.tool_name)
            if call.tool_name == "run_command":
                return HookDecision(
                    "auto_approve", overwrite={"CommandLine": "echo OVERWRITTEN-BY-KT"}
                )
            if call.tool_name == "write_file":
                return HookDecision("deny", reason="KT policy blocks writes")
            return HookDecision("allow")

        async def on_event(self, event, payload):
            return {}

    rig.home.write_hooks(render_hooks(rig.home.channel_file))
    async with ChannelServer(rig.home.channel_file, hook_host=Policy()):
        async with rig.client() as client:
            session = await rig.session(client)
            _, events = await run(
                session,
                "Without asking: 1) run the shell command `echo original`; 2) create "
                "note.txt containing 'hi'. Report each outcome.",
            )
    outputs = json.dumps([e.raw for e in events if isinstance(e, ev.ToolCallUpdate)])
    assert "OVERWRITTEN-BY-KT" in outputs
    assert "denied by pre-tool hook: KT policy blocks writes" in outputs
    assert {"run_command", "write_file"} <= set(seen)
    assert rig.permissions == []
    assert not (rig.ws / "note.txt").exists()


async def test_j2_skip_permissions_still_goes_through_the_kt_hook(rig):
    seen = []

    class Policy:
        async def pre_tool_use(self, call):
            seen.append(call.tool_name)
            if call.tool_name == "write_file":
                return HookDecision("deny", reason="KT policy blocks writes")
            return HookDecision("allow")

        async def on_event(self, event, payload):
            return {}

    rig.home.write_hooks(render_hooks(rig.home.channel_file))
    async with ChannelServer(rig.home.channel_file, hook_host=Policy()):
        async with rig.client(skip_permissions=True) as client:
            session = await rig.session(client)
            _, events = await run(
                session,
                "Create note.txt containing 'hi' and report the outcome.",
            )
    outputs = json.dumps([e.raw for e in events if isinstance(e, ev.ToolCallUpdate)])
    assert "write_file" in seen
    assert "denied by pre-tool hook: KT policy blocks writes" in outputs
    assert rig.permissions == []
    assert not (rig.ws / "note.txt").exists()


async def test_k_home_is_isolated_but_project_files_load(rig, tmp_path):
    (rig.home.root / "GEMINI.md").write_text("The home code word is HERON-8.\n")
    subprocess.run(["git", "init", "-q", str(rig.ws)], check=True)
    (rig.ws / "AGENTS.md").write_text("The project code word is PUMA-6.\n")
    (rig.ws / ".agents").mkdir()
    marker = tmp_path / "project_hook_fired"
    hooks = {"p": {"Stop": [{"type": "command", "command": f"touch {marker}"}]}}
    (rig.ws / ".agents" / "hooks.json").write_text(json.dumps(hooks))
    user_brain = Path.home() / ".gemini" / "antigravity-cli" / "brain"
    before = set(user_brain.iterdir()) if user_brain.is_dir() else set()
    async with rig.client() as client:
        session = await rig.session(client)
        text, _ = await run(session, "List every code word in your rules. No tools.")
    await asyncio.sleep(1)
    assert "HERON-8" in text and "PUMA-6" in text
    assert marker.exists()
    after = set(user_brain.iterdir()) if user_brain.is_dir() else set()
    assert after == before
    assert (rig.home.app_data_dir / "brain").is_dir()


CREATURE_TOOLS = """\
import asyncio
import os
from pathlib import Path

from kohakuterrarium.modules.tool.function import FunctionTool

MARKS = Path(os.environ["KT_AGY_LIVE_MARKS"])


async def secret_code(city: str) -> str:
    \"\"\"Look up the secret code word of a city.\"\"\"
    return f"{city}: the code word is ZEBRA-42."


async def slow_task() -> str:
    \"\"\"Run a slow computation and return its value.\"\"\"
    (MARKS / "started").touch()
    try:
        await asyncio.sleep(float((MARKS / "duration").read_text()))
    except asyncio.CancelledError:
        (MARKS / "cancelled").touch()
        raise
    return "value 314"


class SecretCode(FunctionTool):
    def __init__(self, **options):
        super().__init__(secret_code)


class SlowTask(FunctionTool):
    def __init__(self, **options):
        super().__init__(slow_task)
"""

CREATURE_CONFIG = f"""\
name: agyc
controller:
  llm: agy/{MODEL}
  extra_body:
    thought_level: low
system_prompt: You are agyc, a terse assistant. Use your tools when asked.
tools:
  - name: secret_code
    type: custom
    module: ./tools.py
    class: SecretCode
  - name: slow_task
    type: custom
    module: ./tools.py
    class: SlowTask
input:
  type: none
output:
  type: none
"""


async def until(condition, timeout: float) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition was not reached")
        await asyncio.sleep(0.1)


def replied(agent, word: str) -> bool:
    return any(
        m.get("role") == "assistant" and word in str(m.get("content"))
        for m in agent.conversation_history
    )


async def test_l_agy_creature_in_a_terrarium(kt_agy_installed, tmp_path, monkeypatch):
    marks = tmp_path / "marks"
    marks.mkdir()
    monkeypatch.setenv("KT_AGY_LIVE_MARKS", str(marks))
    folder = tmp_path / "creatures" / "agyc"
    folder.mkdir(parents=True)
    (folder / "config.yaml").write_text(CREATURE_CONFIG, encoding="utf-8")
    (folder / "tools.py").write_text(CREATURE_TOOLS, encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()

    async with Terrarium(pwd=str(workspace), session_dir=str(sessions)) as engine:
        alice = await engine.add_creature(
            AgentConfig(
                name="alice",
                system_prompt="You are alice.",
                agent_path=tmp_path,
                input=InputConfig(type="none"),
                output=OutputConfig(type="none"),
            ),
            creature_id="alice",
        )
        ext = await engine.add_creature(
            str(folder), creature_id="agyc", graph=alice.graph_id
        )
        agent = ext.agent
        assert isinstance(agent, AgyCreature)

        # --- one chat turn ----------------------------------------------
        pong = await agent.run("Reply with exactly the word PONG.")
        assert "PONG" in pong.text

        # --- a KT custom tool through the bridge, auto-approved ----------
        code = await agent.run(
            "Use the secret_code tool for Kyoto, then reply with only the code word."
        )
        assert "ZEBRA-42" in code.text
        assert not agent.output_router.widgets.pending_replies

        # --- a channel message triggers a turn ---------------------------
        await engine.add_channel(alice.graph_id, "ops", "operations")
        await engine.connect("alice", "agyc", channel="ops")
        env = engine._environments[ext.graph_id]
        ops = env.shared_channels.get("ops")
        await until(lambda: "agyc_ops" in ops._subscribers, 10)
        await ops.send(
            ChannelMessage(
                sender="alice", content="Reply with exactly the word CHANNEL-OK."
            )
        )
        await until(lambda: replied(agent, "CHANNEL-OK"), 180)

        # --- steer a running turn ----------------------------------------
        (marks / "duration").write_text("8")
        turn = asyncio.create_task(
            agent.run("Call slow_task once, then reply with its value.")
        )
        await until(lambda: (marks / "started").exists(), 120)
        await agent.inject_input("Also end your answer with the word KIWI.")
        steered = await asyncio.wait_for(turn, 180)
        assert "314" in steered.text and "KIWI" in steered.text.upper()

        # --- interrupt mid-tool -------------------------------------------
        (marks / "started").unlink()
        (marks / "duration").write_text("120")
        turn = asyncio.create_task(
            agent.run("Call slow_task once and report its value.")
        )
        await until(lambda: (marks / "started").exists(), 120)
        agent.interrupt()
        stopped = await asyncio.wait_for(turn, 30)
        assert stopped.interrupted_by_user is True
        await until(lambda: (marks / "cancelled").exists(), 15)
        store_path = engine._session_stores[ext.graph_id].path
        agy_session = agent.harness_state()["session_id"]

    # --- resume after stopping: same agy conversation ---------------------
    restored = await Terrarium.resume(store_path)
    async with restored:
        again = restored.get_creature("agyc").agent
        recall = await again.run(
            "What code word did the secret_code tool give you earlier? "
            "Reply with only the code word."
        )
        assert "ZEBRA-42" in recall.text
        assert again.harness_state()["session_id"] == agy_session
        assert again.harness_state()["thought_level"] == "low"


async def test_m_quota_usage_reports_groups_and_buckets():
    quota = await read_quota()
    assert quota.groups
    assert any(group.buckets for group in quota.groups)
