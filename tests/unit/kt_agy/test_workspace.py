"""Agy home layout, custom agent files and hooks.json generation."""

import json
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from kt_agy.launch import bootstrap
from kt_agy.workspace import AgentSpec, AgyHome, render_hooks
from kt_agy.workspace.agent_file import to_yaml
from kt_agy.workspace.hooks import join_command, shell_path
from kt_agy.workspace.hook_host import HookCall, HookDecision

if sys.platform == "win32":
    import _winapi


def split_front(text: str) -> tuple[dict, str]:
    assert text.startswith("---\n")
    head, body = text[4:].split("\n---\n", 1)
    return yaml.safe_load(head), body


def test_agent_file_frontmatter_and_body():
    spec = AgentSpec(
        "kt-main",
        'Kohaku: "quoted" & colon: yes',
        "  You are Kohaku.\n\n# Rules\n- be brief\n",
        tools=["read_file", "run_command"],
        model="pro",
        extra={
            "mcpServers": [
                {
                    "name": "kt",
                    "command": "/py",
                    "args": ["-m", "x"],
                    "env": {"A": "1"},
                    "tools": {"weather": {"eager": True}},
                }
            ]
        },
    )
    front, body = split_front(spec.render())
    assert front == {
        "name": "kt-main",
        "description": 'Kohaku: "quoted" & colon: yes',
        "tools": ["read_file", "run_command"],
        "model": "pro",
        "mainAgent": True,
        "subagent": False,
        "mcpServers": [
            {
                "name": "kt",
                "command": "/py",
                "args": ["-m", "x"],
                "env": {"A": "1"},
                "tools": {"weather": {"eager": True}},
            }
        ],
    }
    assert body == "\nYou are Kohaku.\n\n# Rules\n- be brief\n"


def test_agent_file_without_allow_list_omits_tools():
    front, _ = split_front(AgentSpec("a", "d", "p").render())
    assert "tools" not in front
    front, _ = split_front(AgentSpec("a", "d", "p", tools=[]).render())
    assert front["tools"] == []


def test_invalid_agent_name():
    for name in ("", "../x", "a b", "-x"):
        with pytest.raises(ValueError):
            AgentSpec(name, "d", "p")


def test_to_yaml_empty_values():
    assert yaml.safe_load(
        to_yaml({"a": {}, "b": [], "c": None, "d": [{"x": [1, 2]}]})
    ) == {
        "a": {},
        "b": [],
        "c": None,
        "d": [{"x": [1, 2]}],
    }


def test_home_layout(tmp_path):
    home = AgyHome(tmp_path / "home").prepare()
    assert json.loads(home.mcp_config_file.read_text()) == {"mcpServers": {}}
    assert home.agents_dir.is_dir() and home.pid_dir.is_dir()
    if os.name != "nt":
        assert stat.S_IMODE(home.kt_dir.stat().st_mode) == 0o700
    assert home.config_dir == tmp_path / "home" / "config"
    assert home.app_data_dir == tmp_path / "home" / "antigravity-cli"
    assert home.channel_file == tmp_path / "home" / "kt" / "channel.json"
    assert home.launch_options() == {
        "gemini_dir": tmp_path / "home",
        "include_default_customizations": False,
    }
    path = home.write_agent(AgentSpec("kt-main", "d", "p"))
    assert path == home.agents_dir / "kt-main.md"
    home.remove_agent("kt-main")
    assert not path.exists()
    home.write_mcp_config({"kt": {"command": "x"}})
    home.prepare()
    assert json.loads(home.mcp_config_file.read_text()) == {
        "mcpServers": {"kt": {"command": "x"}}
    }


def test_hooks_json(tmp_path):
    channel = tmp_path / "with space" / "c.json"
    hooks = render_hooks(
        channel,
        pre_tool_matcher="mcp_kt_.*|run_command",
        loop_events=("Stop",),
        python="/py",
        timeout=90,
    )
    definition = hooks["kt-agy"]
    entry = definition["PreToolUse"][0]
    assert entry["matcher"] == "mcp_kt_.*|run_command"
    handler = entry["hooks"][0]
    assert (handler["type"], handler["timeout"]) == ("command", 90)
    if sys.platform != "win32":
        assert shlex.split(handler["command"]) == [
            "/py",
            "-c",
            bootstrap("kt_agy.workspace.hook_command"),
            "--channel",
            str(channel),
            "--event",
            "PreToolUse",
            "--on-error",
            "deny",
        ]
    assert "PostToolUse" not in definition
    stop = definition["Stop"][0]
    assert "--event Stop" in stop["command"]
    home = AgyHome(tmp_path / "home").prepare()
    home.write_hooks(hooks)
    assert json.loads(home.hooks_file.read_text()) == hooks
    assert render_hooks(channel, pre_tool_matcher=None) == {}
    with pytest.raises(ValueError):
        render_hooks(channel, loop_events=("Bogus",))


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("\\\\?\\C:\\a\\python.exe", "C:\\a\\python.exe"),
        ("\\\\?\\c:\\a b\\python.exe", "c:\\a b\\python.exe"),
        ("\\\\?\\UNC\\srv\\share\\python.exe", "\\\\srv\\share\\python.exe"),
        ("\\\\?\\unc\\srv\\share\\python.exe", "\\\\srv\\share\\python.exe"),
        ("C:\\a\\python.exe", "C:\\a\\python.exe"),
        ("\\\\?\\Volume{1234}\\python.exe", "\\\\?\\Volume{1234}\\python.exe"),
        ("\\\\.\\C:\\python.exe", "\\\\.\\C:\\python.exe"),
        ("\\\\srv\\share\\python.exe", "\\\\srv\\share\\python.exe"),
        ("/usr/bin/python3", "/usr/bin/python3"),
    ],
)
def test_shell_path(path, expected):
    assert shell_path(path) == expected


def test_join_command_strips_the_extended_prefix_only_on_windows():
    argv = ["\\\\?\\C:\\KT\\python.exe", "-c", "print(1); x", "\\\\?\\C:\\ch.json"]
    command = join_command(argv, platform="win32")
    assert command == 'C:\\KT\\python.exe -c "print(1); x" \\\\?\\C:\\ch.json'
    assert join_command(["/py", "-c", "print(1)"], platform="linux") == (
        "/py -c 'print(1)'"
    )
    spaced = join_command(["C:\\K T\\python.exe", "-c", "x"], platform="win32")
    assert spaced == '"C:\\K T\\python.exe" -c x'


def run_like_agy(command: str) -> subprocess.CompletedProcess:
    """``command`` run the way agy runs a hook on Windows."""
    return subprocess.run(
        f'cmd /s /c "{command} --help"',
        capture_output=True,
        text=True,
        timeout=120,
    )


def spaced_python(tmp_path) -> str:
    """This interpreter reached through a junction whose name holds a space."""
    exe = Path(sys.executable)
    root = exe.parents[1] if (exe.parents[1] / "pyvenv.cfg").exists() else exe.parent
    link = tmp_path / "python dir"
    _winapi.CreateJunction(str(root), str(link))
    return str(link / exe.relative_to(root))


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe hook launch")
def test_hook_command_runs_under_cmd_from_extended_and_spaced_paths(tmp_path):
    channel = tmp_path / "c.json"
    extended = "\\\\?\\" + sys.executable
    unfixed = subprocess.list2cmdline(
        [extended, "-c", bootstrap("kt_agy.workspace.hook_command")]
    )
    assert run_like_agy(unfixed).returncode != 0
    for python in (extended, spaced_python(tmp_path)):
        hooks = render_hooks(channel, python=python)
        command = hooks["kt-agy"]["PreToolUse"][0]["hooks"][0]["command"]
        assert "\\\\?\\" not in command.split(" -c ")[0]
        result = run_like_agy(command)
        assert result.returncode == 0, result.stderr
        assert "usage: kt-agy-hook" in result.stdout


def test_hook_decision_and_call():
    assert HookDecision(
        "deny", "r", permission_overrides=["command(ls)"]
    ).to_wire() == {
        "decision": "deny",
        "reason": "r",
        "permissionOverrides": ["command(ls)"],
    }
    assert HookDecision().to_wire() == {"decision": "allow"}
    with pytest.raises(ValueError):
        HookDecision("maybe")
    call = HookCall.from_payload({"toolCall": "bad"})
    assert (call.tool_name, call.args) == ("", {})
