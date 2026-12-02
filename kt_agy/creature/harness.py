"""Process and session lifecycle of an ``AgyCreature``.

One ``agy acp`` process per creature, started with the creature's own agy
home, plus the loopback channel its MCP bridge and hook command call back
on. The process starts with a new creature (a resumed one waits for its saved
state to name the home); the agy session opens on the first turn (or on
resume), so it gets the creature's final prompt and tools. When
the system prompt, working folder or KT tool set changed since the session
opened, :meth:`_agy_ensure` restarts the process between turns and resumes
the same agy session, so agy keeps its conversation. Never mid-turn.
"""

import asyncio
from pathlib import Path
from typing import Any

from kohakuterrarium.utils.logging import get_logger

from kt_agy.acp.client import AcpClient
from kt_agy.acp.process import AgyLaunch, find_agy
from kt_agy.acp.session import AcpSession
from kt_agy.channel.server import ChannelServer
from kt_agy.creature import registry
from kt_agy.creature.defaults import load_defaults
from kt_agy.creature.home import (
    AGENT_NAME,
    new_home,
    remove_home,
    saved_home,
    write_session_marker,
)
from kt_agy.creature.options import AgyOptions, parse_options
from kt_agy.creature.policy import ApprovalBroker, CreatureHookHost
from kt_agy.creature.render import KT_SERVER
from kt_agy.creature.tools import CreatureToolHost
from kt_agy.errors import AcpRpcError
from kt_agy.mcp_bridge.config import bridge_config_entry, bridge_session_server
from kt_agy.version import check_agy_version
from kt_agy.workspace.agent_file import AgentSpec
from kt_agy.workspace.hooks import render_hooks
from kt_agy.workspace.layout import AgyHome

logger = get_logger(__name__)

CLOSE_TIMEOUT = 5.0
STATE_VERSION = 1


class AgyHarnessMixin:
    """``open_harness`` / ``close_harness`` / resume, and the agy session."""

    config: Any
    host: Any
    executor: Any
    llm: Any
    llm_profile: Any
    session_store: Any
    _agy_apply_config: Any

    def _init_agy_harness_state(self) -> None:
        self._agy_options = AgyOptions()
        self._agy_binary: str | None = None
        self._agy_home: AgyHome | None = None
        self._agy_home_used = False
        self._agy_channel: ChannelServer | None = None
        self._agy_client: AcpClient | None = None
        self._agy_session: AcpSession | None = None
        self._agy_session_id: str | None = None
        self._agy_applied: tuple | None = None
        self._agy_launched: tuple | None = None
        self._agy_saved_config: dict[str, str] = {}
        self._agy_lock = asyncio.Lock()
        self._agy_tool_host: CreatureToolHost | None = None
        self._agy_hook_host: CreatureHookHost | None = None
        self._agy_approvals: ApprovalBroker | None = None

    # ── hooks ───────────────────────────────────────────────────

    async def open_harness(self) -> None:
        """Check agy and its options; start agy unless a resume is about to pick the home.

        Options are the profile's ``extra_body`` over the package defaults.
        """
        profile = self.llm_profile
        defaults = await asyncio.to_thread(load_defaults)
        self._agy_options = parse_options(
            getattr(profile, "extra_body", None) if profile is not None else None,
            defaults,
        )
        self._agy_binary = find_agy(self._agy_options.agy_path)
        await check_agy_version(self._agy_binary)
        self._agy_tool_host = CreatureToolHost(self.host)
        self._agy_hook_host = CreatureHookHost(self.host, self.config.name)
        self._agy_approvals = ApprovalBroker(
            self.host, self._agy_options.approval_timeout
        )
        if self._agy_resume_expected():
            registry.track(self)
            return
        async with self._agy_lock:
            await self._agy_start_process(self._agy_signature())
        registry.track(self)

    async def close_harness(self) -> None:
        """Close the agy session and process; keep the home when it can be resumed."""
        if self._agy_approvals is not None:
            self._agy_approvals.cancel_all()
        async with self._agy_lock:
            await self._agy_stop_process()
            home = self._agy_home
            if home is not None and self.session_store is None:
                await asyncio.to_thread(remove_home, home)
                self._agy_home = None
                self._agy_session_id = None
            elif self._agy_home_used:
                await self._agy_mark_session()
        registry.untrack(self)

    def harness_state(self) -> dict[str, Any]:
        """The agy session id, home and session settings to resume with."""
        session = self._agy_session
        applied = self._agy_applied
        state: dict[str, Any] = {
            "version": STATE_VERSION,
            "session_id": self._agy_session_id,
            "home": str(self._agy_home.root) if self._agy_home is not None else None,
            "cwd": applied[1] if applied else None,
            "model": getattr(self.llm, "model", "") or None,
            "thought_level": self._agy_saved_config.get("thought_level"),
            "mode": self._agy_saved_config.get("mode"),
        }
        if session is not None:
            state["model"] = session.option_value("model") or state["model"]
            state["thought_level"] = session.option_value("thought_level")
            state["mode"] = session.option_value("mode")
        return state

    async def restore_harness(self, state: dict[str, Any]) -> None:
        """Reopen the saved home and ``session/resume`` the saved agy session."""
        await self._agy_ensure(state)

    async def system_prompt_changed(self, prompt: str) -> None:
        logger.debug(
            "System prompt changed; agy picks it up when the next turn starts",
            creature=self.config.name,
        )

    def _agy_resume_expected(self) -> bool:
        """A persisted or already-used creature: its saved state picks the home."""
        if not self.supports("resume"):
            return False
        return self.session_store is not None or getattr(self, "_turn_index", 0) > 0

    # ── session management ──────────────────────────────────────

    def _agy_cwd(self) -> Path:
        working = getattr(self.executor, "_working_dir", None)
        return Path(working or Path.cwd()).resolve()

    def _agy_alive(self) -> bool:
        return self._agy_alive_client(self._agy_client)

    def _agy_signature(self) -> tuple[str, str, tuple[str, ...]]:
        """What a running agy session was set up with: prompt, cwd, KT tool names."""
        tools = tuple(self._agy_tool_host.names()) if self._agy_tool_host else ()
        return self.host.system_prompt(), str(self._agy_cwd()), tools

    def _agy_launch_key(self, signature: tuple) -> tuple:
        """What the process itself was started with: launch options, cwd, and
        in ``replace`` mode the prompt and tools baked into the custom agent."""
        options = self._agy_options
        launch = (
            options.agy_path,
            options.system_prompt_mode,
            options.builtin_tools,
            options.sandbox,
            options.add_dirs,
            options.disable_telemetry,
            options.skip_permissions,
        )
        if options.replace_prompt:
            return (launch, *signature)
        return (launch, signature[1])

    def agy_restart_pending(self) -> bool:
        """Whether the running agy restarts when the next turn starts.

        True after a launch option (e.g. a sandbox variant) or, in ``replace``
        mode, the prompt or tools changed since agy started.
        """
        if self._agy_launched is None or not self._agy_alive():
            return False
        return self._agy_launched != self._agy_launch_key(self._agy_signature())

    async def _agy_ensure(self, state: dict[str, Any] | None = None) -> AcpSession:
        """The open agy session, starting or restarting agy as needed."""
        async with self._agy_lock:
            if state is not None:
                await self._agy_adopt(state)
            signature = self._agy_signature()
            stale_session = (
                self._agy_session is not None and self._agy_applied != signature
            )
            stale_process = self._agy_launched != self._agy_launch_key(signature)
            if self._agy_alive() and (stale_session or stale_process):
                logger.info(
                    "Restarting agy to apply a new prompt, folder or tool set",
                    creature=self.config.name,
                )
                await self._agy_stop_process()
            if not self._agy_alive():
                await self._agy_stop_process()
                await self._agy_start_process(signature)
            if self._agy_session is None:
                await self._agy_open_session(signature)
            assert self._agy_session is not None
            return self._agy_session

    async def _agy_adopt(self, state: dict[str, Any]) -> None:
        """Take over the home and session id of a saved harness state."""
        saved = saved_home(state.get("home"))
        if saved is None:
            if state.get("home"):
                logger.warning(
                    "The saved agy home is gone; agy starts a fresh conversation",
                    creature=self.config.name,
                    home=str(state.get("home")),
                )
            return
        current = self._agy_home
        if current is None or current.root.resolve() != saved.root.resolve():
            await self._agy_stop_process()
            if current is not None and not self._agy_home_used:
                await asyncio.to_thread(remove_home, current)
            self._agy_home = saved
            self._agy_home_used = True
        session_id = state.get("session_id")
        if isinstance(session_id, str) and session_id != self._agy_session_id:
            await self._agy_stop_process()
            self._agy_session_id = session_id
        self._agy_saved_config = {
            key: str(state[key])
            for key in ("thought_level", "mode")
            if isinstance(state.get(key), str)
        }

    def _agy_agent_spec(self, home: AgyHome, prompt: str) -> AgentSpec:
        """The custom agent whose body replaces agy's system prompt."""
        tools = self._agy_tool_host.names() if self._agy_tool_host else []
        entry = bridge_config_entry(
            home.channel_file, name=KT_SERVER, eager_tools=list(tools)
        )
        builtin = self._agy_options.builtin_tools
        return AgentSpec(
            AGENT_NAME,
            f"KohakuTerrarium creature {self.config.name}",
            prompt.strip() or f"You are {self.config.name}.",
            tools=list(builtin) if builtin is not None else None,
            extra={"mcpServers": [{"name": KT_SERVER, **entry}]},
        )

    async def _agy_start_process(self, signature: tuple) -> None:
        home = self._agy_home or new_home(self.config.name)
        self._agy_home = home
        await asyncio.to_thread(home.prepare)
        options = self._agy_options
        channel = ChannelServer(
            home.channel_file,
            tool_hosts={"default": self._agy_tool_host},
            hook_host=self._agy_hook_host,
        )
        await channel.start()
        self._agy_channel = channel
        home.write_hooks(render_hooks(home.channel_file))
        agent = None
        if options.replace_prompt:
            home.write_agent(self._agy_agent_spec(home, signature[0]))
            agent = AGENT_NAME
        else:
            home.remove_agent(AGENT_NAME)
        launch = AgyLaunch(
            binary=self._agy_binary or find_agy(options.agy_path),
            cwd=Path(signature[1]),
            add_dirs=[Path(folder).expanduser() for folder in options.add_dirs],
            agent=agent,
            sandbox=options.sandbox,
            disable_telemetry=options.disable_telemetry,
            skip_permissions=options.skip_permissions,
            **home.launch_options(),
        )
        client = AcpClient(
            launch,
            pid_dir=home.pid_dir,
            permission_handler=self._agy_approvals,
            check_version=False,
        )
        self._agy_client = client
        try:
            await client.start()
        except BaseException:
            await self._agy_stop_process()
            raise
        self._agy_launched = self._agy_launch_key(signature)
        logger.info(
            "agy acp started",
            creature=self.config.name,
            home=str(home.root),
            prompt_mode=options.system_prompt_mode,
        )

    async def _agy_open_session(self, signature: tuple) -> None:
        client = self._agy_client
        channel_file = self._agy_home.channel_file
        prompt, cwd, _ = signature
        servers = [bridge_session_server(channel_file, name=KT_SERVER)]
        append = None if self._agy_options.replace_prompt else (prompt or None)
        session: AcpSession | None = None
        if self._agy_session_id:
            try:
                session = await client.resume_session(
                    self._agy_session_id,
                    Path(cwd),
                    servers,
                    system_prompt_append=append,
                )
            except AcpRpcError as exc:
                logger.warning(
                    "The saved agy session cannot be resumed; agy starts a fresh "
                    "conversation",
                    creature=self.config.name,
                    agy_session=self._agy_session_id,
                    error=str(exc),
                )
        if session is None:
            session = await client.new_session(
                Path(cwd), servers, system_prompt_append=append
            )
        self._agy_session = session
        self._agy_session_id = session.session_id
        self._agy_home_used = True
        self._agy_applied = signature
        await self._agy_apply_config(session)
        await self._agy_mark_session()

    async def _agy_mark_session(self) -> None:
        """Record the KT session file in the home (for the homes dashboard)."""
        home, store = self._agy_home, self.session_store
        path = getattr(store, "path", None) if store is not None else None
        if home is None or not path:
            return
        try:
            await asyncio.to_thread(
                write_session_marker, home, str(path), self.config.name
            )
        except OSError as exc:
            logger.debug("Cannot record the agy home's session", error=str(exc))

    async def _agy_stop_process(self) -> None:
        """Close the session, the process and the channel; keeps the session id."""
        session, self._agy_session = self._agy_session, None
        client, self._agy_client = self._agy_client, None
        channel, self._agy_channel = self._agy_channel, None
        self._agy_launched = None
        if session is not None and self._agy_alive_client(client):
            try:
                await asyncio.wait_for(session.close(), CLOSE_TIMEOUT)
            except Exception as exc:
                logger.debug("agy session/close failed", error=str(exc))
        if client is not None:
            await client.close()
        if channel is not None:
            await channel.close()

    @staticmethod
    def _agy_alive_client(client: AcpClient | None) -> bool:
        connection = getattr(client, "_connection", None) if client else None
        return connection is not None and not connection.is_closed
