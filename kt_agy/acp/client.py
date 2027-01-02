"""Asyncio ACP client for ``agy acp``: process, handshake, sessions, routing.

kt-agy is a plain ACP client: agy runs its own agent loop and kt-agy only
sends prompts, reads updates and answers agy's requests.
"""

import asyncio
from pathlib import Path
from typing import Any

from kohakuterrarium.utils.logging import get_logger

from kt_agy.acp.events import SessionEvent, parse_update
from kt_agy.acp.permissions import PermissionHandler, parse_request, reject_all
from kt_agy.acp.process import AgyLaunch, AgyProcess
from kt_agy.acp.rpc import (
    METHOD_NOT_FOUND,
    JsonRpcConnection,
    RpcMethodError,
    TraceHook,
)
from kt_agy.acp.session import AcpSession
from kt_agy.errors import (
    AcpConnectionClosed,
    AcpProtocolError,
    AgyProcessError,
    sign_in_command,
)

logger = get_logger(__name__)

PROTOCOL_VERSION = 1
INITIALIZE_TIMEOUT = 60.0
CLIENT_INFO = {
    "name": "kohakuterrarium-kt-agy",
    "title": "KohakuTerrarium",
    "version": "0.1.0",
}

REFUSED_PREFIXES = ("fs/", "terminal/")
EARLY_EVENTS = 256
EARLY_SESSIONS = 16


def system_prompt_meta(append: str) -> dict[str, Any]:
    """``_meta`` for session/new|load|resume that appends to agy's system prompt."""
    return {"antigravity": {"systemPrompt": {"append": append}}}


def fork_meta(message_id: str) -> dict[str, Any]:
    """``_meta`` for session/fork that names the last message of the copy."""
    return {"jetbrains": {"air": {"fork": {"version": 1, "messageId": message_id}}}}


def stdio_mcp_server(
    name: str, command: str, args: list[str], env: dict[str, str] | None = None
) -> dict[str, Any]:
    """One ``mcpServers`` entry for a stdio MCP server."""
    return {
        "name": name,
        "command": command,
        "args": list(args),
        "env": [{"name": k, "value": v} for k, v in (env or {}).items()],
    }


class AcpClient:
    """One ``agy acp`` process and the sessions opened on it. A ``version`` that is given
    was checked before."""

    def __init__(
        self,
        launch: AgyLaunch,
        *,
        pid_dir: Path | None = None,
        permission_handler: PermissionHandler | None = None,
        trace: TraceHook | None = None,
        version: tuple[int, int, int] | None = None,
    ):
        self.process = AgyProcess(launch, pid_dir)
        self.process.version = version
        self.permission_handler: PermissionHandler = permission_handler or reject_all
        self.trace = trace
        self._connection: JsonRpcConnection | None = None
        self._sessions: dict[str, AcpSession] = {}
        self._early: dict[str, list[SessionEvent]] = {}
        self._watch: asyncio.Task | None = None
        self.init_result: dict[str, Any] = {}

    @property
    def connection(self) -> JsonRpcConnection:
        if self._connection is None:
            raise AcpConnectionClosed("agy acp is not running")
        return self._connection

    @property
    def agent_capabilities(self) -> dict[str, Any]:
        caps = self.init_result.get("agentCapabilities")
        return caps if isinstance(caps, dict) else {}

    @property
    def prompt_capabilities(self) -> dict[str, Any]:
        caps = self.agent_capabilities.get("promptCapabilities")
        return caps if isinstance(caps, dict) else {}

    @property
    def session_capabilities(self) -> dict[str, Any]:
        caps = self.agent_capabilities.get("sessionCapabilities")
        return caps if isinstance(caps, dict) else {}

    @property
    def agent_meta(self) -> dict[str, Any]:
        meta = self.agent_capabilities.get("_meta")
        return meta if isinstance(meta, dict) else {}

    @property
    def auth_methods(self) -> list[dict[str, Any]]:
        methods = self.init_result.get("authMethods")
        return methods if isinstance(methods, list) else []

    async def start(self) -> dict[str, Any]:
        """Start the process and run ``initialize``; returns its result."""
        await self.process.start(check_version=self.process.version is None)
        self._connection = JsonRpcConnection(
            self.process.stdout,
            self.process.stdin,
            on_request=self._on_request,
            on_notification=self._on_notification,
            trace=self.trace,
            sign_in=sign_in_command(self.process.version),
        )
        self._connection.start()
        self._watch = asyncio.create_task(self._watch_exit())
        try:
            result = await self._connection.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                    "clientInfo": CLIENT_INFO,
                },
                timeout=INITIALIZE_TIMEOUT,
            )
        except (AcpConnectionClosed, asyncio.TimeoutError) as exc:
            stderr = self.process.stderr_text()
            await self.close()
            raise AgyProcessError(
                f"agy acp failed to initialize: {exc}", stderr
            ) from exc
        if (
            not isinstance(result, dict)
            or result.get("protocolVersion") != PROTOCOL_VERSION
        ):
            await self.close()
            raise AcpProtocolError(f"Unsupported ACP initialize answer: {result!r}")
        self.init_result = result
        return result

    async def new_session(
        self,
        cwd: Path,
        mcp_servers: list[dict[str, Any]] | None = None,
        *,
        system_prompt_append: str | None = None,
        additional_directories: list[Path] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> AcpSession:
        params = self._session_params(
            cwd, mcp_servers, system_prompt_append, additional_directories, meta
        )
        result = await self.connection.request("session/new", params)
        if not isinstance(result, dict) or not result.get("sessionId"):
            raise AcpProtocolError(f"session/new returned no sessionId: {result!r}")
        session = self._open(str(result["sessionId"]))
        session.apply_result(result)
        return session

    async def load_session(
        self,
        session_id: str,
        cwd: Path,
        mcp_servers: list[dict[str, Any]] | None = None,
        *,
        system_prompt_append: str | None = None,
        additional_directories: list[Path] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> AcpSession:
        """``session/load``: replayed history arrives as the session's events."""
        return await self._reopen(
            "session/load",
            session_id,
            cwd,
            mcp_servers,
            system_prompt_append,
            additional_directories,
            meta,
        )

    async def resume_session(
        self,
        session_id: str,
        cwd: Path,
        mcp_servers: list[dict[str, Any]] | None = None,
        *,
        system_prompt_append: str | None = None,
        additional_directories: list[Path] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> AcpSession:
        """``session/resume``: reopens without replaying history."""
        return await self._reopen(
            "session/resume",
            session_id,
            cwd,
            mcp_servers,
            system_prompt_append,
            additional_directories,
            meta,
        )

    async def fork_session(
        self,
        session_id: str,
        cwd: Path,
        mcp_servers: list[dict[str, Any]] | None = None,
        *,
        after: str,
        system_prompt_append: str | None = None,
    ) -> AcpSession:
        """``session/fork``: a new session with the history of ``session_id`` up to the end
        of the turn that the message ``after`` is of."""
        params = self._session_params(
            cwd, mcp_servers, system_prompt_append, None, fork_meta(after)
        )
        params["sessionId"] = session_id
        result = await self.connection.request("session/fork", params)
        if not isinstance(result, dict) or not result.get("sessionId"):
            raise AcpProtocolError(f"session/fork returned no sessionId: {result!r}")
        session = self._open(str(result["sessionId"]))
        session.apply_result(result)
        return session

    async def list_sessions(
        self, cwd: Path | None = None, cursor: str | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if cwd is not None:
            params["cwd"] = str(cwd)
        if cursor:
            params["cursor"] = cursor
        result = await self.connection.request("session/list", params)
        return result if isinstance(result, dict) else {}

    def session(self, session_id: str) -> AcpSession | None:
        return self._sessions.get(session_id)

    def forget(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
        self._early.pop(session_id, None)

    async def close(self, timeout: float = 5.0) -> None:
        """Close the stream, then stop the process (terminate, then kill)."""
        if self._watch is not None:
            self._watch.cancel()
        try:
            await self.process.close(timeout)
        finally:
            if self._connection is not None:
                await self._connection.aclose("kt-agy closed the client")

    async def __aenter__(self) -> "AcpClient":
        await self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    def _open(self, session_id: str) -> AcpSession:
        session = self._sessions.get(session_id)
        if session is None:
            session = AcpSession(self, session_id)
            self._sessions[session_id] = session
        for event in self._early.pop(session_id, []):
            session.push(event)
        session.closed = False
        return session

    async def _reopen(
        self,
        method: str,
        session_id: str,
        cwd: Path,
        mcp_servers: list[dict[str, Any]] | None,
        system_prompt_append: str | None,
        additional_directories: list[Path] | None,
        meta: dict[str, Any] | None,
    ) -> AcpSession:
        session = self._open(session_id)
        params = self._session_params(
            cwd, mcp_servers, system_prompt_append, additional_directories, meta
        )
        params["sessionId"] = session_id
        try:
            result = await self.connection.request(method, params)
        except BaseException:
            self.forget(session_id)
            raise
        session.apply_result(result)
        return session

    def _session_params(
        self,
        cwd: Path,
        mcp_servers: list[dict[str, Any]] | None,
        system_prompt_append: str | None,
        additional_directories: list[Path] | None,
        meta: dict[str, Any] | None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "cwd": str(cwd),
            "mcpServers": list(mcp_servers or []),
        }
        if additional_directories:
            params["additionalDirectories"] = [str(d) for d in additional_directories]
        merged = dict(meta or {})
        if system_prompt_append:
            antigravity = dict(merged.get("antigravity") or {})
            antigravity["systemPrompt"] = {"append": system_prompt_append}
            merged["antigravity"] = antigravity
        if merged:
            params["_meta"] = merged
        return params

    def _on_notification(self, method: str, params: Any) -> None:
        if method != "session/update":
            logger.debug("Ignored agy notification", method_name=method)
            return
        event = parse_update(params)
        if event is None:
            return
        session = self._sessions.get(event.session_id)
        if session is None:
            self._keep_early(event)
            return
        session.push(event)

    def _keep_early(self, event: SessionEvent) -> None:
        """Hold an update that arrived before its session object was opened."""
        held = self._early.get(event.session_id)
        if held is None:
            if len(self._early) >= EARLY_SESSIONS:
                self._early.pop(next(iter(self._early)))
            held = self._early[event.session_id] = []
        if len(held) < EARLY_EVENTS:
            held.append(event)
        else:
            logger.debug("Dropped an update for an unknown session")

    async def _on_request(self, method: str, params: Any) -> Any:
        if method == "session/request_permission":
            request = parse_request(params)
            outcome = await self.permission_handler(request)
            return outcome.to_result()
        if method.startswith(REFUSED_PREFIXES):
            logger.info("Refused an agy client request", method_name=method)
            raise RpcMethodError(
                METHOD_NOT_FOUND, f"{method} is not offered by this client"
            )
        logger.info("Refused an unknown agy request", method_name=method)
        raise RpcMethodError(METHOD_NOT_FOUND, f"Method not supported: {method}")

    async def _watch_exit(self) -> None:
        try:
            code = await self.process.wait()
        except asyncio.CancelledError:
            return
        if self._connection is not None and not self._connection.is_closed:
            await asyncio.sleep(0.2)
        logger.info("agy acp exited", returncode=code)
        if self._connection is not None:
            await self._connection.aclose(
                f"agy acp exited with {code}: {self.process.stderr_text()[-500:]}"
            )
