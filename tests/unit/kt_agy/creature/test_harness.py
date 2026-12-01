"""``kt_agy/creature/harness.py``: agy process, home, session, prompt and resume."""

import json
from contextlib import closing
from pathlib import Path

import pytest

from kohakuterrarium.builtins.inputs.none import NoneInput
from kohakuterrarium.session.store import SessionStore

from kt_agy.creature import AgyCreature
from kt_agy.creature.home import AGENT_NAME

from agy_helpers import (
    MetaRecorder,
    agy_config,
    argv_lines,
    build_agy,
    plain_model,
    sent,
)


class NoResume(AgyCreature):
    interfaces = AgyCreature.interfaces - {"resume"}


def flag(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


@pytest.fixture
def store(tmp_path):
    with closing(SessionStore(str(tmp_path / "agy.kohakutr"))) as s:
        yield s


class TestLifecycle:
    async def test_start_turns_prompt_and_folder_changes_then_close(
        self, agy, tmp_path
    ):
        extra = tmp_path / "extra"
        extra.mkdir()
        creature, _ = build_agy(
            tmp_path,
            extra_body={
                "sandbox": True,
                "add_dirs": [str(extra)],
                "thought_level": "low",
                "mode": "auto",
            },
        )
        workspace = (tmp_path / "ws").resolve()
        async with creature:
            # --- agy starts with the creature, in its own home ------------
            [argv] = argv_lines(agy)
            home = Path(flag(argv, "--gemini-dir"))
            assert home.parent == tmp_path / "kt" / "kt-agy" / "creatures"
            assert home.name.startswith("agyc-")
            assert {"--sandbox", "--disable-telemetry"} <= set(argv)
            assert "--include-default-customizations=false" in argv
            assert flag(argv, "--add-dir") == str(extra)
            assert "--agent" not in argv
            assert "--dangerously-skip-permissions" not in argv
            hooks = json.loads((home / "config" / "hooks.json").read_text())
            [entry] = hooks["kt-agy"]["PreToolUse"]
            assert entry["matcher"] == ""
            assert "kt_agy.workspace.hook_command" in entry["hooks"][0]["command"]
            assert sent(agy, "session/new") == []

            # --- the session opens on the first turn with the prompt ------
            result = await creature.run("sysprompt")
            assert result.text == "APPEND=You are agyc."
            [new] = sent(agy, "session/new")
            assert new["cwd"] == str(workspace)
            [server] = new["mcpServers"]
            assert server["name"] == "kt"
            assert server["args"][server["args"].index("--scope") + 1] == "default"
            options = [
                (p["configId"], p["value"])
                for p in sent(agy, "session/set_config_option")
            ]
            assert options == [
                ("model", "gemini-4-hydrogen"),
                ("thought_level", "low"),
                ("mode", "auto"),
            ]
            state = creature.harness_state()
            assert state == {
                "version": 1,
                "session_id": "s-1",
                "home": str(home),
                "cwd": str(workspace),
                "model": "gemini-4-hydrogen",
                "thought_level": "low",
                "mode": "auto",
            }

            # --- no change: the same process and session ------------------
            await creature.run("echo again")
            assert len(argv_lines(agy)) == 1 and len(sent(agy, "session/new")) == 1

            # --- a prompt change restarts agy and resumes the session -----
            creature.update_system_prompt("Extra rule.")
            result = await creature.run("sysprompt")
            assert result.text == "APPEND=You are agyc.\n\nExtra rule."
            assert len(argv_lines(agy)) == 2
            [resumed] = sent(agy, "session/resume")
            assert resumed["sessionId"] == "s-1"
            assert resumed["_meta"]["antigravity"]["systemPrompt"]["append"].endswith(
                "Extra rule."
            )
            assert len(sent(agy, "session/close")) == 1
            options = [p["configId"] for p in sent(agy, "session/set_config_option")]
            assert options.count("model") == 2

            # --- a working folder change does the same --------------------
            other = tmp_path / "other"
            other.mkdir()
            creature.workspace.set(str(other))
            await creature.run("echo moved")
            assert sent(agy, "session/resume")[-1]["cwd"] == str(other.resolve())
            assert flag(argv_lines(agy)[-1], "--gemini-dir") == str(home)
        # --- no session store: nothing can resume, the home goes -------------
        assert not home.exists()
        assert creature.harness_state()["home"] is None

    async def test_replace_mode_runs_a_custom_agent(self, agy, tmp_path):
        creature, _ = build_agy(
            tmp_path,
            extra_body={
                "system_prompt_mode": "replace",
                "builtin_tools": ["read_file"],
            },
        )
        (tmp_path / "ws" / "notes.txt").write_text("hi")
        async with creature:
            [argv] = argv_lines(agy)
            assert flag(argv, "--agent") == AGENT_NAME
            home = Path(flag(argv, "--gemini-dir"))
            agent_file = (home / "config" / "agents" / f"{AGENT_NAME}.md").read_text()
            front, body = agent_file.split("---", 2)[1:]
            assert body.strip() == "You are agyc."
            assert 'tools:\n  - "read_file"' in front
            assert 'mcpServers:\n  - name: "kt"' in front
            assert "glob:\n" in front and "eager: true" in front
            result = await creature.run("sysprompt")
            assert result.text == "AGENT=You are agyc."
            assert "_meta" not in sent(agy, "session/new")[0]
            result = await creature.run('tool glob {"pattern": "*.txt"}')
            assert "notes.txt" in result.text

            creature.update_system_prompt("Be brief.")
            result = await creature.run("sysprompt")
            assert result.text == "AGENT=You are agyc.\n\nBe brief."
            assert len(argv_lines(agy)) == 2

    async def test_append_mode_removes_a_stale_custom_agent(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path)
        async with creature:
            home = Path(flag(argv_lines(agy)[0], "--gemini-dir"))
            stale = home / "config" / "agents" / f"{AGENT_NAME}.md"
            stale.write_text("---\nname: x\n---\nold")
            creature.update_system_prompt("x")
            creature.workspace.set(str(tmp_path))
            await creature.run("echo hi")
            assert not stale.exists()

    async def test_agy_crash_restarts_and_resumes(self, agy, tmp_path):
        creature, out = build_agy(tmp_path)
        async with creature:
            await creature.run("echo one")
            crashed = await creature.run("crash", raise_on_error=False)
            assert crashed.status == "error" and "about to crash" in crashed.text
            assert "agy acp stopped" in crashed.error
            errors = out.of("processing_error")
            assert errors and "agy acp stopped" in errors[-1]["error"]
            result = await creature.run("echo two")
            assert result.text.startswith("two")
            assert len(argv_lines(agy)) == 2
            assert sent(agy, "session/resume")[-1]["sessionId"] == "s-1"

    async def test_a_failed_start_cleans_up_and_reports(self, agy, tmp_path):
        agy.mode("badproto")
        creature, out = build_agy(tmp_path)
        async with creature:
            assert creature._agy_client is None and creature._agy_channel is None
            result = await creature.run("echo hi", raise_on_error=False)
            assert result.status == "error" and "initialize" in result.error
            assert creature._agy_channel is None
            home = creature._agy_home
            assert not home.channel_file.exists()

    async def test_without_resume_agy_starts_even_with_a_store(
        self, agy, tmp_path, store
    ):
        creature = NoResume(
            agy_config(tmp_path), input_module=NoneInput(), output_module=MetaRecorder()
        )
        creature.attach_session_store(store)
        async with creature:
            assert len(argv_lines(agy)) == 1

    async def test_a_wrong_agy_path_fails_the_turn_clearly(self, agy, tmp_path):
        creature, out = build_agy(
            tmp_path, extra_body={"agy_path": str(tmp_path / "nope")}
        )
        async with creature:
            result = await creature.run("echo hi", raise_on_error=False)
            assert result.status == "error" and "agy_path" in result.error
            assert "agy_path" in out.of("processing_error")[-1]["error"]
        assert argv_lines(agy) == []


class TestResume:
    async def test_saved_home_and_session_are_resumed(self, agy, tmp_path, store):
        first, _ = build_agy(tmp_path)
        first.attach_session_store(store)
        async with first:
            await first.run("echo remember")
            home = Path(first.harness_state()["home"])
        assert home.is_dir()

        record = store.state["agyc:external_harness"]
        assert record["state"]["session_id"] == "s-1"
        assert record["state"]["home"] == str(home)

        second, _ = build_agy(tmp_path, extra_body={"thought_level": "low"})
        second.attach_session_store(store)
        async with second:
            assert len(argv_lines(agy)) == 1
            await second.restore_harness(record["state"])
            result = await second.run("echo back")
            assert result.text.startswith("back")
            assert flag(argv_lines(agy)[-1], "--gemini-dir") == str(home)
            [resumed] = sent(agy, "session/resume")
            assert resumed["sessionId"] == "s-1"
            calls = [m.get("method") for m in agy.received() if m.get("method")]
            last_resume = len(calls) - 1 - calls[::-1].index("session/resume")
            assert "session/set_config_option" in calls[last_resume:]
            assert second.harness_state()["thought_level"] == "low"
        assert home.is_dir()

    async def test_a_gone_session_starts_fresh(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path, llm_profile=plain_model())
        async with creature:
            fresh_home = Path(flag(argv_lines(agy)[-1], "--gemini-dir"))
            saved = fresh_home.parent / "saved-home"
            saved.mkdir()
            await creature.restore_harness(
                {"home": str(saved), "session_id": "s-99", "thought_level": "low"}
            )
            assert not fresh_home.exists()
            assert flag(argv_lines(agy)[-1], "--gemini-dir") == str(saved)
            assert creature.harness_state()["session_id"] != "s-99"
            assert sent(agy, "session/resume")[-1]["sessionId"] == "s-99"
            result = await creature.run("echo ok")
            assert result.text.startswith("ok")
            assert creature.harness_state()["thought_level"] == "low"

    async def test_a_missing_home_keeps_the_current_one(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path)
        async with creature:
            home = flag(argv_lines(agy)[-1], "--gemini-dir")
            await creature.restore_harness(
                {"home": str(tmp_path / "gone"), "session_id": "s-7"}
            )
            await creature.run("echo ok")
            assert creature.harness_state()["home"] == home
            assert sent(agy, "session/resume") == []
