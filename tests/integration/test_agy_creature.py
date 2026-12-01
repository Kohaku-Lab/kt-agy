"""Integration: an agy creature folder running inside a real ``Terrarium``.

The creature is a plain folder whose model is ``agy/gemini-4-hydrogen``; the
installed kt-agy package binds that backend to ``AgyCreature``. With the fake
agy on PATH the workflow covers a channel message in, a KT tool called
through the MCP bridge, output wired to a peer, steering, an interrupt, and a
resume of the saved session into the same agy home and conversation.
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

from kohakuterrarium.core.channel import ChannelMessage
from kohakuterrarium.core.config.types import AgentConfig, InputConfig, OutputConfig
from kohakuterrarium.terrarium.engine.engine import Terrarium

from kt_agy.creature import AgyCreature

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake agy is POSIX")

CONFIG = """\
name: agyc
controller:
  llm: agy/gemini-4-hydrogen
  extra_body:
    thought_level: low
system_prompt_file: system.md
tools:
  - name: glob
    type: builtin
input:
  type: none
output:
  type: none
output_wiring:
  - to: alice
"""


def creature_folder(root: Path) -> Path:
    folder = root / "creatures" / "agyc"
    folder.mkdir(parents=True)
    (folder / "config.yaml").write_text(CONFIG, encoding="utf-8")
    (folder / "system.md").write_text("You are {{ agent_name }}, an agy creature.\n")
    return folder


def prompts(agy) -> list[str]:
    return [m["params"]["prompt"][0]["text"] for m in agy.received("session/prompt")]


async def until(condition, timeout: float = 30.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition was not reached")
        await asyncio.sleep(0.02)


class TestAgyCreatureInTerrarium:
    async def test_creature_folder_runs_talks_uses_tools_and_resumes(
        self, kt_agy_installed, agy_on_path, tmp_path
    ):
        agy = agy_on_path
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / "notes.txt").write_text("hello", encoding="utf-8")
        sessions = tmp_path / "sessions"
        sessions.mkdir()
        folder = creature_folder(tmp_path)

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
            # --- built from the folder as the bound class, agy started ----
            assert isinstance(agent, AgyCreature)
            assert agent.llm_identifier() == "agy/gemini-4-hydrogen"
            [argv] = [m["argv"] for m in agy.received() if "argv" in m]
            home = Path(argv[argv.index("--gemini-dir") + 1])
            assert "--agent" not in argv

            # --- joins a channel; the group prompt reaches agy -------------
            await engine.add_channel(alice.graph_id, "ops", "operations")
            await engine.connect("alice", "agyc", channel="ops")
            await engine._runtime_prompt.refresh_creature(ext)
            assert "## Working with the group" in agent.host.system_prompt()
            tool_names = {t.name for t in agent.host.tools()}
            assert {"glob", "send_channel"} <= tool_names

            env = engine._environments[ext.graph_id]
            ops = env.shared_channels.get("ops")
            await until(lambda: "agyc_ops" in ops._subscribers)
            await ops.send(
                ChannelMessage(sender="alice", content='tool glob {"pattern": "*.txt"}')
            )
            await until(
                lambda: any(
                    "notes.txt" in str(m.get("content"))
                    for m in alice.agent.conversation_history
                )
            )
            assert prompts(agy)[0] == (
                '[Channel \'ops\' from alice]: tool glob {"pattern": "*.txt"}'
            )
            [new] = [m["params"] for m in agy.received("session/new")]
            assert "## Working with the group" in (
                new["_meta"]["antigravity"]["systemPrompt"]["append"]
            )
            assert new["cwd"] == str(workspace.resolve())
            hook_answers = [m for m in agy.received() if m.get("hook") == "mcp_kt_glob"]
            assert json.loads(hook_answers[0]["answer"]) == {"decision": "auto_approve"}
            wired = [
                str(m.get("content"))
                for m in alice.agent.conversation_history
                if "notes.txt" in str(m.get("content"))
            ]
            assert "heard [Channel 'ops' from alice]" in wired[0]

            # --- steer a running turn --------------------------------------
            turn = asyncio.create_task(agent.run("slow 1"))
            await until(lambda: prompts(agy)[-1] == "slow 1")
            await agent.inject_input("add KIWI")
            steered = await turn
            assert "[steer: add KIWI]" in steered.text and "slow done" in steered.text

            # --- interrupt ------------------------------------------------
            turn = asyncio.create_task(agent.run("wait"))
            await until(lambda: prompts(agy)[-1] == "wait")
            agent.interrupt()
            interrupted = await asyncio.wait_for(turn, 10)
            assert interrupted.interrupted_by_user is True
            assert agy.received("session/cancel")
            store_path = engine._session_stores[ext.graph_id].path
            agy_session = agent.harness_state()["session_id"]
            options_before = len(agy.received("session/set_config_option"))

        assert home.is_dir()
        starts_before = len([m for m in agy.received() if "argv" in m])

        # --- resume: same home, same agy conversation, settings re-applied --
        restored = await Terrarium.resume(store_path)
        async with restored:
            again = restored.get_creature("agyc").agent
            assert isinstance(again, AgyCreature)
            result = await again.run("echo after resume")
            assert result.text.startswith("after resume")
            argv = [m["argv"] for m in agy.received() if "argv" in m][-1]
            assert argv[argv.index("--gemini-dir") + 1] == str(home)
            resumed = [m["params"] for m in agy.received("session/resume")]
            assert resumed[-1]["sessionId"] == agy_session
            applied = [
                (m["params"]["configId"], m["params"]["value"])
                for m in agy.received("session/set_config_option")[options_before:]
            ]
            assert ("model", "gemini-4-hydrogen") in applied
            assert ("thought_level", "low") in applied
            starts = [m["argv"] for m in agy.received() if "argv" in m][starts_before:]
            assert len(starts) == 1
            assert [p.name for p in home.parent.iterdir()] == [home.name]
            history = [m["content"] for m in again.conversation_history]
            assert "echo after resume" in history
