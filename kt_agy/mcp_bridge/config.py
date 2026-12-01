"""How agy is told to launch the bridge: ACP ``mcpServers`` and mcp_config entries."""

from pathlib import Path
from typing import Any

from kt_agy.acp.client import stdio_mcp_server
from kt_agy.channel.protocol import CHANNEL_ENV
from kt_agy.launch import module_argv

BRIDGE_MODULE = "kt_agy.mcp_bridge.server"


def bridge_argv(
    channel_file: Path,
    scope: str = "default",
    name: str = "kt",
    python: str | None = None,
) -> tuple[str, list[str]]:
    """The command and args that start the bridge for ``scope``."""
    return module_argv(
        BRIDGE_MODULE,
        ["--channel", str(channel_file), "--scope", scope, "--name", name],
        python,
    )


def bridge_session_server(
    channel_file: Path,
    scope: str = "default",
    name: str = "kt",
    python: str | None = None,
) -> dict[str, Any]:
    """The bridge as one ACP ``session/new`` ``mcpServers`` entry."""
    command, args = bridge_argv(channel_file, scope, name, python)
    return stdio_mcp_server(name, command, args, {CHANNEL_ENV: str(channel_file)})


def bridge_config_entry(
    channel_file: Path,
    scope: str = "default",
    name: str = "kt",
    python: str | None = None,
    eager_tools: list[str] | None = None,
    timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """The bridge as an ``mcp_config.json`` ``mcpServers`` value."""
    command, args = bridge_argv(channel_file, scope, name, python)
    entry: dict[str, Any] = {
        "command": command,
        "args": args,
        "env": {CHANNEL_ENV: str(channel_file)},
    }
    if eager_tools:
        entry["tools"] = {tool: {"eager": True} for tool in eager_tools}
    if timeout_seconds is not None:
        entry["timeoutSeconds"] = timeout_seconds
    return entry
