"""A per-creature agy home: the folder passed to ``agy acp --gemini-dir``.

agy reads its personal customizations from ``<home>/config`` and keeps its
app data in ``<home>/antigravity-cli``, so a KT-owned home replaces the
user's ``~/.gemini`` for that creature. KT's own files live in ``<home>/kt``.
"""

import json
import os
from pathlib import Path
from typing import Any

from kt_agy.workspace.agent_file import AgentSpec


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class AgyHome:
    """Paths and writers for one isolated agy configuration."""

    def __init__(self, root: Path):
        self.root = Path(root)

    @property
    def config_dir(self) -> Path:
        return self.root / "config"

    @property
    def agents_dir(self) -> Path:
        return self.config_dir / "agents"

    @property
    def hooks_file(self) -> Path:
        return self.config_dir / "hooks.json"

    @property
    def mcp_config_file(self) -> Path:
        return self.config_dir / "mcp_config.json"

    @property
    def app_data_dir(self) -> Path:
        return self.root / "antigravity-cli"

    @property
    def kt_dir(self) -> Path:
        return self.root / "kt"

    @property
    def channel_file(self) -> Path:
        return self.kt_dir / "channel.json"

    @property
    def pid_dir(self) -> Path:
        return self.kt_dir / "pids"

    def prepare(self) -> "AgyHome":
        """Create the folders and an empty MCP config. Can be to_thread."""
        for folder in (self.config_dir, self.agents_dir, self.kt_dir, self.pid_dir):
            folder.mkdir(parents=True, exist_ok=True)
        if self.kt_dir.exists() and os.name != "nt":
            os.chmod(self.kt_dir, 0o700)
        if not self.mcp_config_file.exists():
            self.write_mcp_config({})
        return self

    def agent_file(self, name: str) -> Path:
        return self.agents_dir / f"{name}.md"

    def write_agent(self, spec: AgentSpec) -> Path:
        path = self.agent_file(spec.name)
        _write_atomic(path, spec.render())
        return path

    def remove_agent(self, name: str) -> None:
        self.agent_file(name).unlink(missing_ok=True)

    def write_hooks(self, hooks: dict[str, Any]) -> Path:
        _write_atomic(self.hooks_file, json.dumps(hooks, indent=2))
        return self.hooks_file

    def write_mcp_config(self, servers: dict[str, Any]) -> Path:
        _write_atomic(
            self.mcp_config_file, json.dumps({"mcpServers": servers}, indent=2)
        )
        return self.mcp_config_file

    def launch_options(self) -> dict[str, Any]:
        """``AgyLaunch`` fields that point agy at this home."""
        return {"gemini_dir": self.root, "include_default_customizations": False}
