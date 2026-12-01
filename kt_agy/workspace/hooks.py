"""``hooks.json`` whose hooks call back into KT through the hook command."""

import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from kt_agy.launch import module_argv

HOOK_MODULE = "kt_agy.workspace.hook_command"
HOOK_NAME = "kt-agy"
DEFAULT_TIMEOUT = 600
MATCHER_EVENTS = ("PreToolUse", "PostToolUse")
LOOP_EVENTS = ("SessionStart", "PreInvocation", "PostInvocation", "Stop")


def join_command(argv: list[str]) -> str:
    """One shell command line for the current platform."""
    if sys.platform == "win32":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def hook_command(
    channel_file: Path,
    event: str,
    *,
    python: str | None = None,
    on_error: str = "deny",
) -> str:
    command, args = module_argv(
        HOOK_MODULE,
        ["--channel", str(channel_file), "--event", event, "--on-error", on_error],
        python,
    )
    return join_command([command, *args])


def render_hooks(
    channel_file: Path,
    *,
    pre_tool_matcher: str | None = "",
    post_tool_matcher: str | None = None,
    loop_events: tuple[str, ...] = (),
    python: str | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    on_error: str = "deny",
) -> dict[str, Any]:
    """The ``hooks.json`` object; a ``None`` matcher leaves that event out."""
    definition: dict[str, Any] = {}
    matchers = {"PreToolUse": pre_tool_matcher, "PostToolUse": post_tool_matcher}
    for event, matcher in matchers.items():
        if matcher is None:
            continue
        handler = {
            "type": "command",
            "command": hook_command(
                channel_file, event, python=python, on_error=on_error
            ),
            "timeout": timeout,
        }
        definition[event] = [{"matcher": matcher, "hooks": [handler]}]
    for event in loop_events:
        if event not in LOOP_EVENTS:
            raise ValueError(f"Unknown agy hook event: {event}")
        definition[event] = [
            {
                "type": "command",
                "command": hook_command(channel_file, event, python=python),
                "timeout": timeout,
            }
        ]
    return {HOOK_NAME: definition} if definition else {}
