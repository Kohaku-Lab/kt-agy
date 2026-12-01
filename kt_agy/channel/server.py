"""KT-side end of the local channel: serves tool hosts and the hook host.

Binds loopback TCP on a free port, writes the connection file, checks each
peer's token, then answers ``tools/list``, ``tools/call`` and ``hook/event``.
"""

import asyncio
import hmac
import secrets
from pathlib import Path
from typing import Any

from kohakuterrarium.utils.logging import get_logger

from kt_agy.channel import protocol
from kt_agy.channel.protocol import (
    AUTH_TIMEOUT,
    LINE_LIMIT,
    ChannelInfo,
    decode,
    encode,
    write_info,
)
from kt_agy.mcp_bridge.host import ToolHost, ToolResult
from kt_agy.workspace.hook_host import HookCall, HookHost

logger = get_logger(__name__)

DEFAULT_SCOPE = "default"
LOOPBACK = "127.0.0.1"


class ChannelServer:
    """Serves ``tool_hosts`` (by scope) and ``hook_host`` to agy's helpers."""

    def __init__(
        self,
        info_path: Path,
        *,
        tool_hosts: dict[str, ToolHost] | None = None,
        hook_host: HookHost | None = None,
    ):
        self.info_path = info_path
        self.tool_hosts: dict[str, ToolHost] = dict(tool_hosts or {})
        self.hook_host = hook_host
        self.info: ChannelInfo | None = None
        self._server: asyncio.base_events.Server | None = None
        self._connections: set[asyncio.Task] = set()

    async def start(self) -> ChannelInfo:
        token = secrets.token_urlsafe(32)
        self._server = await asyncio.start_server(
            self._accept, LOOPBACK, 0, limit=LINE_LIMIT
        )
        port = self._server.sockets[0].getsockname()[1]
        self.info = ChannelInfo(LOOPBACK, int(port), token)
        write_info(self.info_path, self.info)
        logger.debug("KT channel listening", port=port)
        return self.info

    async def close(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
        connections = list(self._connections)
        for task in connections:
            task.cancel()
        if connections:
            await asyncio.gather(*connections, return_exceptions=True)
        if server is not None:
            await server.wait_closed()
        self.info_path.unlink(missing_ok=True)

    async def __aenter__(self) -> "ChannelServer":
        await self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def _accept(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._connections.add(task)
        try:
            if await self._authenticate(reader, writer):
                await self._serve(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            if task is not None:
                self._connections.discard(task)
            writer.close()

    async def _authenticate(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> bool:
        assert self.info is not None
        try:
            line = await asyncio.wait_for(reader.readline(), AUTH_TIMEOUT)
            hello = decode(line)
        except (asyncio.TimeoutError, ValueError):
            return False
        token = hello.get("auth")
        if not isinstance(token, str) or not hmac.compare_digest(
            token.encode(), self.info.token.encode()
        ):
            logger.warning("Refused a KT channel peer with a wrong token")
            writer.write(encode({"ok": False, "error": "unauthorized"}))
            await writer.drain()
            return False
        writer.write(encode({"ok": True}))
        await writer.drain()
        return True

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        lock = asyncio.Lock()
        handlers: dict[Any, asyncio.Task] = {}
        try:
            while True:
                line = await reader.readline()
                if not line:
                    return
                try:
                    message = decode(line)
                except ValueError:
                    continue
                if message.get("method") == protocol.METHOD_CANCEL:
                    target = handlers.get((message.get("params") or {}).get("id"))
                    if target is not None:
                        target.cancel()
                    continue
                msg_id = message.get("id")
                task = asyncio.create_task(self._answer(message, writer, lock))
                handlers[msg_id] = task
                task.add_done_callback(lambda _t, key=msg_id: handlers.pop(key, None))
        finally:
            for task in list(handlers.values()):
                task.cancel()

    async def _answer(
        self,
        message: dict[str, Any],
        writer: asyncio.StreamWriter,
        lock: asyncio.Lock,
    ) -> None:
        reply: dict[str, Any] = {"id": message.get("id")}
        try:
            reply["result"] = await self.dispatch(
                str(message.get("method", "")), message.get("params") or {}
            )
        except asyncio.CancelledError:
            logger.debug("KT channel request cancelled", request_id=message.get("id"))
            return
        except Exception as exc:
            logger.warning("KT channel request failed", error=str(exc))
            reply["error"] = {"message": str(exc)}
        async with lock:
            try:
                writer.write(encode(reply))
                await writer.drain()
            except ConnectionError:
                pass

    async def dispatch(self, method: str, params: dict[str, Any]) -> Any:
        match method:
            case protocol.METHOD_TOOLS_LIST:
                host = self._tool_host(params)
                return {"tools": [spec.to_wire() for spec in await host.list_tools()]}
            case protocol.METHOD_TOOLS_CALL:
                host = self._tool_host(params)
                arguments = params.get("arguments")
                try:
                    result = await host.call_tool(
                        str(params.get("name", "")),
                        arguments if isinstance(arguments, dict) else {},
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("KT tool failed", error=str(exc))
                    result = ToolResult.text(f"Tool failed: {exc}", is_error=True)
                return result.to_wire()
            case protocol.METHOD_HOOK:
                return await self._hook(params)
        raise ValueError(f"Unknown channel method: {method}")

    def _tool_host(self, params: dict[str, Any]) -> ToolHost:
        scope = str(params.get("scope") or DEFAULT_SCOPE)
        host = self.tool_hosts.get(scope)
        if host is None:
            raise ValueError(f"No KT tools are offered for scope {scope!r}")
        return host

    async def _hook(self, params: dict[str, Any]) -> dict[str, Any]:
        event = str(params.get("event", ""))
        payload = params.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        if self.hook_host is None:
            raise ValueError("No KT hook host is installed")
        if event == "PreToolUse":
            decision = await self.hook_host.pre_tool_use(HookCall.from_payload(payload))
            return decision.to_wire()
        return await self.hook_host.on_event(event, payload)
