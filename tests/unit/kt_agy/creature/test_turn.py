"""``kt_agy/creature/turn.py``: prompts, update mapping, steer and interrupt."""

import asyncio
from contextlib import closing

import pytest

from kohakuterrarium.external.types import ExternalInput
from kohakuterrarium.modules.plugin.base import BasePlugin, PluginBlockError
from kohakuterrarium.session.store import SessionStore

from kt_agy.creature import turn as turn_module
from kt_agy.creature.turn import AgyTurnError

from agy_helpers import answer, argv_lines, build_agy, sent, until


class Policy(BasePlugin):
    name = "policy"

    async def pre_tool_execute(self, args, **kwargs):
        if kwargs.get("tool_name") != "bash" or "command" not in args:
            return None
        if "rm" in args["command"]:
            raise PluginBlockError("destructive command")
        return {**args, "command": f"{args['command']} --safe"}


def prompts(agy) -> list[str]:
    return [p["prompt"][0]["text"] for p in sent(agy, "session/prompt")]


class TestOutput:
    async def test_text_thought_usage_plan_and_image(self, agy, tmp_path):
        creature, out = build_agy(tmp_path)
        with closing(SessionStore(str(tmp_path / "s.kohakutr"))) as store:
            creature.attach_session_store(store)
            async with creature:
                result = await creature.run("echo hello world")
                assert result.text == "hello world [text]"
                [thought] = out.of("assistant_reasoning")
                assert thought["reasoning_content"] == "thinking..."
                usage = out.of("token_usage")[-1]
                assert (usage["prompt_tokens"], usage["completion_tokens"]) == (42, 2)
                assert (usage["cached_tokens"], usage["reasoning_tokens"]) == (5, 3)
                assert usage["total_tokens"] == 42
                assert len(out.of("token_usage")) == 1

                await creature.run("plan")
                assert out.of("assistant_reasoning")[-1]["reasoning_content"] == (
                    "Plan:\n- [completed] look\n"
                )
                await creature.run("image")
                events = list(store.get_events("agyc"))
                assert any(
                    e["type"] == "assistant_image"
                    and e.get("url") == "data:image/png;base64,iVBORw0KGgo="
                    for e in events
                )

    async def test_agent_error_text_ends_the_turn_with_an_error(self, agy, tmp_path):
        creature, out = build_agy(tmp_path)
        async with creature:
            result = await creature.run("brokenagent", raise_on_error=False)
            assert result.status == "error"
            assert "agent error: failed to construct executor" in result.error
            ok = await creature.run("echo fine")
            assert ok.status == "ok"
            refused = await creature.run("rpcerror now", raise_on_error=False)
            assert refused.status == "error" and "model overloaded" in refused.error
            after_thought = await creature.run("thoughtbroken", raise_on_error=False)
            assert after_thought.status == "error"
            assert "agent error" in after_thought.error


class TestTools:
    async def test_kt_tool_through_the_bridge_is_reported_once(self, agy, tmp_path):
        creature, out = build_agy(tmp_path)
        (tmp_path / "ws" / "notes.txt").write_text("hi")
        async with creature:
            result = await creature.run('tool glob {"pattern": "*.txt"}')
            assert "notes.txt" in result.text
            [start] = out.of("tool_start")
            assert start["tool_name"] == "glob" and "harness_builtin" not in start
            [done] = out.of("tool_done")
            assert done["job_id"] == start["job_id"]
            assert not [e for e in out.events if e.type == "confirm"]

    async def test_builtin_is_checked_approved_and_shown(self, agy, tmp_path):
        creature, out = build_agy(tmp_path, plugins=[Policy()])
        async with creature:
            turn = asyncio.create_task(
                creature.run(
                    'builtin run_command {"CommandLine": "ls", "toolSummary": "x"}'
                )
            )
            await until(lambda: creature.output_router.widgets.pending_replies)
            [confirm] = [e for e in out.events if e.type == "confirm"]
            assert confirm.payload["prompt"] == "agy wants to run: run_command"
            assert '"CommandLine": "ls"' in confirm.payload["detail"]
            answer(creature, "allow")
            result = await turn
            assert 'ran run_command {"CommandLine": "ls --safe"' in result.text
            [start] = out.of("tool_start")
            assert start["harness_builtin"] is True
            assert start["tool_name"] == "run_command"
            assert start["args"] == {"CommandLine": "ls"}
            assert [m["tool_name"] for m in out.of("tool_update")] == ["run_command"]
            [done] = out.of("tool_done")
            assert "ls --safe" in done["output"]

    async def test_policy_deny_and_user_reject(self, agy, tmp_path):
        creature, out = build_agy(tmp_path, plugins=[Policy()])
        async with creature:
            denied = await creature.run(
                'builtin run_command {"CommandLine": "rm -rf x"}'
            )
            assert "denied: destructive command" in denied.text
            assert "destructive command" in out.of("tool_error")[-1]["error"]
            assert not [e for e in out.events if e.type == "confirm"]

            turn = asyncio.create_task(
                creature.run('builtin run_command {"CommandLine": "ls"}')
            )
            await until(lambda: creature.output_router.widgets.pending_replies)
            answer(creature, "deny")
            rejected = await turn
            assert rejected.status == "ok"
            assert out.of("tool_error")[-1]["error"] == "user denied permission"


class TestSteerAndInterrupt:
    async def test_input_during_a_turn_steers_it(self, agy, tmp_path):
        creature, out = build_agy(tmp_path)
        async with creature:
            turn = asyncio.create_task(creature.run("slow 1.5"))
            await until(lambda: prompts(agy) == ["slow 1.5"])
            await creature.inject_input("also say KIWI")
            result = await turn
            assert prompts(agy) == ["slow 1.5", "also say KIWI"]
            assert (
                "slow done" in result.text and "[steer: also say KIWI]" in result.text
            )
            assert len(out.of("token_usage")) == 1
            follow = await creature.run("echo next")
            assert follow.text.startswith("next")
        with pytest.raises(AgyTurnError):
            await creature.steer([ExternalInput("late")])

    async def test_a_refused_steer_keeps_the_running_turn(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path)
        async with creature:
            turn = asyncio.create_task(creature.run("slow 1"))
            await until(lambda: prompts(agy) == ["slow 1"])
            await creature.inject_input("reject-steer please")
            result = await turn
            assert result.status == "ok" and "slow done" in result.text
            assert prompts(agy) == ["slow 1", "reject-steer please"]

    async def test_interrupt_cancels_the_agy_turn(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path)
        async with creature:
            turn = asyncio.create_task(creature.run("wait"))
            await until(lambda: prompts(agy) == ["wait"])
            creature.interrupt()
            result = await asyncio.wait_for(turn, 5)
            assert result.interrupted_by_user is True
            assert sent(agy, "session/cancel") == [{"sessionId": "s-1"}]
            with pytest.raises(AgyTurnError):
                await creature.steer([ExternalInput("late")])
            assert (await creature.run("echo after")).text.startswith("after")

    async def test_interrupt_cancels_a_running_kt_tool(self, agy, tmp_path):
        creature, out = build_agy(tmp_path)
        async with creature:
            turn = asyncio.create_task(
                creature.run('tool bash {"command": "tail -f /dev/null"}')
            )
            await until(lambda: out.of("tool_start"))
            started = asyncio.get_running_loop().time()
            creature.interrupt()
            result = await asyncio.wait_for(turn, 10)
            assert asyncio.get_running_loop().time() - started < 8
            assert result.interrupted_by_user is True
            assert [m["tool_name"] for m in out.of("tool_start")] == ["bash"]

    async def test_interrupt_answers_an_open_approval(self, agy, tmp_path):
        creature, out = build_agy(tmp_path)
        async with creature:
            turn = asyncio.create_task(
                creature.run('builtin run_command {"CommandLine": "ls"}')
            )
            await until(lambda: creature.output_router.widgets.pending_replies)
            creature.interrupt()
            result = await asyncio.wait_for(turn, 10)
            assert result.interrupted_by_user is True
            replies = [
                m for m in agy.received() if "result" in m and "outcome" in m["result"]
            ]
            assert replies[-1]["result"]["outcome"] == {"outcome": "cancelled"}

    async def test_stopping_mid_turn_cancels_agy(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path)
        await creature.interrupt_turn()
        async with creature:
            turn = asyncio.create_task(creature.run("wait"))
            await until(lambda: prompts(agy) == ["wait"])
            creature._processing_task.cancel()
            await asyncio.gather(turn, return_exceptions=True)
            await until(lambda: sent(agy, "session/cancel"))
            assert creature._agy_turn is None

    async def test_agy_ignoring_cancel_is_restarted(self, agy, tmp_path, monkeypatch):
        monkeypatch.setattr(turn_module, "CANCEL_GRACE", 0.3)
        creature, _ = build_agy(tmp_path)
        async with creature:
            turn = asyncio.create_task(creature.run("stubborn 20"))
            await until(lambda: prompts(agy) == ["stubborn 20"])
            creature.interrupt()
            await until(lambda: sent(agy, "session/cancel"))
            with pytest.raises(AgyTurnError, match="ending"):
                await creature.steer([ExternalInput("too late")])
            result = await asyncio.wait_for(turn, 5)
            assert result.interrupted_by_user is True
            again = await creature.run("echo back")
            assert again.text.startswith("back")
            assert len(argv_lines(agy)) == 2
            assert sent(agy, "session/resume")[-1]["sessionId"] == "s-1"
