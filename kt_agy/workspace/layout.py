"""A per-creature agy home: the folder passed to ``agy acp --gemini-dir``.

agy reads its personal customizations from ``<home>/config`` and keeps its
app data in ``<home>/antigravity-cli``, so a KT-owned home replaces the
user's ``~/.gemini`` for that creature. KT's own files live in ``<home>/kt``.

Without a keyring (Android, Linux in a container, over SSH, in WSL) agy keeps its login
as files in its app data. A KT-owned home has links to those of the user there. It has the
user's installation ids too: one computer is one installation of agy.
"""

import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from kohakuterrarium.utils.logging import get_logger

from kt_agy.workspace.agent_file import AgentSpec
from kt_agy.workspace.installation import take_installation

logger = get_logger(__name__)

APP_DATA = "antigravity-cli"
LOGIN_FILE = "antigravity-oauth-token"
# The login of `agy acp --login`, that of `agy login`, and the mark that the second counts.
LOGIN_FILES = (LOGIN_FILE, f"{LOGIN_FILE}-unified", f"{LOGIN_FILE}-unified-session")


def users_app_data() -> Path:
    """Where the user's own agy keeps its data."""
    return Path.home() / ".gemini" / APP_DATA


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _lead(link: Path, login: Path) -> None:
    """Make ``link`` lead to ``login``. On Windows, where few users may make links, only
    while ``login`` is there."""
    is_there = login.exists()
    if sys.platform == "win32" and not is_there:
        link.unlink(missing_ok=True)
        return
    if link.is_symlink():
        leads = link.exists() and link.samefile(login)
        if leads or (not is_there and os.readlink(link) == str(login)):
            return
    fresh = link.with_name(f"{link.name}.{uuid.uuid4().hex[:8]}")
    fresh.symlink_to(login)
    fresh.replace(link)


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
        return self.root / APP_DATA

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
        """Create the folders, an empty MCP config, the way to the login and the ids of
        this computer, before agy starts here. Can be to_thread."""
        for folder in (self.config_dir, self.agents_dir, self.kt_dir, self.pid_dir):
            folder.mkdir(parents=True, exist_ok=True)
        if self.kt_dir.exists() and os.name != "nt":
            os.chmod(self.kt_dir, 0o700)
        if not self.mcp_config_file.exists():
            self.write_mcp_config({})
        self.lead_to_login()
        take_installation(self.app_data_dir, users_app_data())
        return self

    def lead_to_login(self) -> None:
        """Link the login files of this home to those of the user, which may not be there
        yet. Can be to_thread.

        agy puts a file of its own in place of a link when it renews the login, so this
        is done again and again; the login of the user is the one that counts. Where agy
        uses a keyring it finds the login without the links.
        """
        theirs = users_app_data()
        try:
            self.app_data_dir.mkdir(parents=True, exist_ok=True)
            for name in LOGIN_FILES:
                _lead(self.app_data_dir / name, theirs / name)
        except OSError as exc:
            logger.warning(
                "agy may not find its login: no link to it can be made",
                home=str(self.root),
                error=str(exc),
            )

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
