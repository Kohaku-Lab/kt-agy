"""Agy home layout, custom agent files and hooks.json generation."""

import json
import os
import shlex
import stat
import sys

import pytest
import yaml

from kt_agy.launch import bootstrap
from kt_agy.workspace import AgentSpec, AgyHome, render_hooks
from kt_agy.workspace.agent_file import to_yaml
from kt_agy.workspace.hook_host import HookCall, HookDecision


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
