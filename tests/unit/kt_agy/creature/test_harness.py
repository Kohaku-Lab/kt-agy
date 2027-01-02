"""``kt_agy/creature/harness.py``: agy process, home, session, prompt and resume."""

import json
import sys
from contextlib import closing
from pathlib import Path

import pytest

from kohakuterrarium.builtins.inputs.none import NoneInput
from kohakuterrarium.session.store import SessionStore

from kt_agy.creature import AgyCreature
from kt_agy.creature.home import AGENT_NAME, copy_home, new_home
from kt_agy.errors import AgySessionLostError
from kt_agy.discovery import fetch_models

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
            assert "--sandbox" in argv
            assert not [arg for arg in argv if "telemetry" in arg]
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

            # --- an addition comes with the next message, to the same agy -
            creature.update_system_prompt("Be brief.")
            await creature.run("echo added")
            assert "Be brief." in json.dumps(sent(agy, "session/prompt")[-1])
            assert len(argv_lines(agy)) == 1

            # --- a new prompt restarts agy and resumes the session --------
            creature.update_system_prompt("Extra rule.", replace=True)
            result = await creature.run("sysprompt")
            assert result.text == "APPEND=Extra rule."
            assert len(argv_lines(agy)) == 2
            [resumed] = sent(agy, "session/resume")
            assert resumed["sessionId"] == "s-1"
            told = resumed["_meta"]["antigravity"]["systemPrompt"]["append"]
            assert told == "Extra rule."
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

            creature.update_system_prompt("Be brief.", replace=True)
            result = await creature.run("sysprompt")
            assert result.text == "AGENT=Be brief."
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

    async def test_the_user_is_told_when_agy_loses_the_conversation(
        self, agy, tmp_path
    ):
        creature, out = build_agy(tmp_path)
        async with creature:
            await creature.run("echo one")
            [state] = creature._agy_home.root.rglob("fake_state.json")
            state.unlink()
            creature.update_system_prompt("Extra rule.", replace=True)
            result = await creature.run("recall")
            assert result.text == "heard before: nothing"
            assert (await creature.run("sysprompt")).text == "APPEND=Extra rule."
            assert len(argv_lines(agy)) == 2
        if hasattr(creature.host, "begins_anew"):
            [told] = out.of("file_note")
            assert told["note"]["kind"] == "new_conversation"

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


@pytest.mark.skipif(sys.platform == "win32", reason="few users there may make links")
@pytest.mark.parametrize(
    ("version", "command", "kind"),
    [("1.5.20", "agy acp --login", ""), ("1.6.7", "agy login", "-unified")],
)
class TestWithoutAKeyring:
    async def test_one_sign_in_counts_for_every_home(
        self, agy, tmp_path, store, version, command, kind
    ):
        """Else a phone says "not signed in" however often its user signs in."""
        agy.mode("no-keyring")
        agy.version(version)
        folder = Path.home() / ".gemini/antigravity-cli"
        every = "antigravity-oauth-token*"
        old = folder / "antigravity-oauth-token"
        login = folder / f"{old.name}{kind}"

        def sign_in(account: str) -> None:
            folder.mkdir(parents=True, exist_ok=True)
            # What an earlier sign-in left does not count beside a new one.
            old.write_text(json.dumps({"account": "before", "expired": True}))
            login.write_text(json.dumps({"account": account, "expired": True}))
            if kind:
                (folder / f"{login.name}-session").touch()

        creature, _ = build_agy(tmp_path)
        creature.attach_session_store(store)
        async with creature:
            # --- the home was there before the login ----------------------
            result = await creature.run("whoami", raise_on_error=False)
            assert result.status == "error" and f"`{command}`" in result.error
            sign_in("first")
            assert (await creature.run("whoami")).text == "first"
            assert len(argv_lines(agy)) == 1 and await fetch_models()

            # --- agy renewed it in a file of its own, then another account -
            sign_in("second")
            assert (await creature.run("whoami")).text == "second"
            state = creature.harness_state()

            # --- a copy of the session takes no login along ----------------
            home = Path(state["home"])
            own = home / "antigravity-cli" / login.name
            assert own.is_file() and not own.is_symlink()
            copied = copy_home(creature._agy_home, new_home("copy"))
            assert not list(copied.app_data_dir.glob(every))

        # --- signed out: no home keeps the login ---------------------------
        for one in folder.glob(every):
            one.unlink()
        homes = tmp_path / "kt" / "kt-agy"
        assert not [one for one in homes.rglob(every) if one.is_file()]
        later, _ = build_agy(tmp_path)
        later.attach_session_store(store)
        async with later:
            await later.restore_harness(state)
            result = await later.run("whoami", raise_on_error=False)
            assert result.status == "error" or result.text == "None"
            sign_in("third")
            assert (await later.run("whoami")).text == "third"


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
            with pytest.raises(AgySessionLostError):
                await creature.restore_harness(
                    {"home": str(saved), "session_id": "s-99", "thought_level": "low"}
                )
            assert not fresh_home.exists()
            assert flag(argv_lines(agy)[-1], "--gemini-dir") == str(saved)
            assert sent(agy, "session/resume")[-1]["sessionId"] == "s-99"
            result = await creature.run("echo ok")
            assert result.text.startswith("ok")
            state = creature.harness_state()
            assert state["thought_level"] == "low"
            assert state["session_id"] not in (None, "s-99")

    async def test_a_missing_home_keeps_the_current_one(self, agy, tmp_path):
        creature, _ = build_agy(tmp_path)
        async with creature:
            home = flag(argv_lines(agy)[-1], "--gemini-dir")
            with pytest.raises(AgySessionLostError):
                await creature.restore_harness(
                    {"home": str(tmp_path / "gone"), "session_id": "s-7"}
                )
            await creature.run("echo ok")
            assert creature.harness_state()["home"] == home
            assert sent(agy, "session/resume") == []
