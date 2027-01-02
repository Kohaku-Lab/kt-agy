"""Newline-delimited JSON-RPC 2.0 over a pair of asyncio streams.

Routes answers to the requests waiting for them, hands notifications and
peer requests to the installed handlers, and fails every waiting request when
the stream ends.
"""

import asyncio
import itertools
import json
from collections.abc import Awaitable, Callable
from typing import Any

from kohakuterrarium.utils.logging import get_logger

from kt_agy.errors import (
    SIGN_IN_COMMAND,
    AcpConnectionClosed,
    AcpRpcError,
    rpc_error,
)

logger = get_logger(__name__)

METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

RequestHandler = Callable[[str, Any], Awaitable[Any]]
NotificationHandler = Callable[[str, Any], Awaitable[None] | None]
TraceHook = Callable[[str, dict[str, Any]], None]


class RpcMethodError(Exception):
    """Raised by a request handler to answer with a JSON-RPC error."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


async def _refuse(method: str, _params: Any) -> Any:
    raise RpcMethodError(METHOD_NOT_FOUND, f"Method not supported: {method}")


class JsonRpcConnection:
    """One JSON-RPC peer on ``reader`` / ``writer``.

    ``trace`` sees every decoded message as ``("in" | "out", message)``. ``sign_in`` is the
    command that an answer without a login names.
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        on_request: RequestHandler | None = None,
        on_notification: NotificationHandler | None = None,
        trace: TraceHook | None = None,
        sign_in: str = SIGN_IN_COMMAND,
    ):
        self._reader = reader
        self._writer = writer
        self.on_request: RequestHandler = on_request or _refuse
        self.on_notification = on_notification
        self.trace = trace
        self._sign_in = sign_in
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._tasks: set[asyncio.Task] = set()
        self._write_lock = asyncio.Lock()
        self._read_task: asyncio.Task | None = None
        self._closed_reason: str | None = None
        self.closed = asyncio.Event()

    def start(self) -> None:
        if self._read_task is None:
            self._read_task = asyncio.create_task(self._read_loop())

    @property
    def is_closed(self) -> bool:
        return self.closed.is_set()

    async def request(
        self, method: str, params: Any = None, timeout: float | None = None
    ) -> Any:
        """Send a request and wait for its result; JSON-RPC errors raise."""
        if self.is_closed:
            raise AcpConnectionClosed(self._closed_reason or "connection closed")
        msg_id = next(self._ids)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = future
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            message["params"] = params
        try:
            await self._send(message)
            if timeout is None:
                return await future
            return await asyncio.wait_for(future, timeout)
        finally:
            self._pending.pop(msg_id, None)

    async def notify(self, method: str, params: Any = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        await self._send(message)

    async def aclose(self, reason: str = "connection closed") -> None:
        """Stop reading and fail every waiting request."""
        if self._read_task is not None and not self._read_task.done():
            self._read_task.cancel()
            try:
                await self._read_task
            except (asyncio.CancelledError, Exception):
                pass
        self._shutdown(reason)
        for task in list(self._tasks):
            task.cancel()

    async def _send(self, message: dict[str, Any]) -> None:
        if self.is_closed:
            raise AcpConnectionClosed(self._closed_reason or "connection closed")
        if self.trace is not None:
            self.trace("out", message)
        data = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
        async with self._write_lock:
            try:
                self._writer.write(data.encode("utf-8") + b"\n")
                await self._writer.drain()
            except (ConnectionError, RuntimeError) as exc:
                self._shutdown(f"write failed: {exc}")
                raise AcpConnectionClosed(f"write failed: {exc}") from exc

    async def _read_loop(self) -> None:
        reason = "agy closed its output"
        try:
            while True:
                line = await self._reader.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("Dropped a non-JSON line from agy", line=line[:200])
                    continue
                if not isinstance(message, dict):
                    logger.warning("Dropped a non-object JSON-RPC message")
                    continue
                if self.trace is not None:
                    self.trace("in", message)
                self._dispatch(message)
        except (ConnectionError, ValueError) as exc:
            reason = f"read failed: {exc}"
        finally:
            self._shutdown(reason)

    def _dispatch(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        msg_id = message.get("id")
        if method is None:
            self._resolve(msg_id, message)
            return
        if msg_id is None:
            self._handle_notification(method, message.get("params"))
            return
        self._spawn(self._handle_request(msg_id, method, message.get("params")))

    def _resolve(self, msg_id: Any, message: dict[str, Any]) -> None:
        future = self._pending.get(msg_id) if isinstance(msg_id, int) else None
        if future is None or future.done():
            logger.debug("Answer for an unknown request id", request_id=msg_id)
            return
        error = message.get("error")
        if error is not None:
            if not isinstance(error, dict):
                error = {"code": INTERNAL_ERROR, "message": str(error)}
            future.set_exception(
                rpc_error(
                    int(error.get("code", INTERNAL_ERROR)),
                    str(error.get("message", "")),
                    error.get("data"),
                    self._sign_in,
                )
            )
            return
        future.set_result(message.get("result"))

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _handle_notification(self, method: str, params: Any) -> None:
        """Run the handler inline so notifications keep their stream order."""
        if self.on_notification is None:
            return
        try:
            result = self.on_notification(method, params)
        except Exception as exc:
            logger.warning(
                "Notification handler failed", method_name=method, error=str(exc)
            )
            return
        if asyncio.iscoroutine(result):
            self._spawn(_logged(method, result))

    async def _handle_request(self, msg_id: Any, method: str, params: Any) -> None:
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id}
        try:
            reply["result"] = await self.on_request(method, params)
        except RpcMethodError as exc:
            reply["error"] = _error_body(exc.code, exc.message, exc.data)
        except asyncio.CancelledError:
            reply["error"] = _error_body(INTERNAL_ERROR, "request cancelled")
        except Exception as exc:
            logger.warning("Request handler failed", method_name=method, error=str(exc))
            reply["error"] = _error_body(INTERNAL_ERROR, str(exc))
        if self.is_closed:
            return
        try:
            await self._send(reply)
        except AcpConnectionClosed:
            pass

    def _shutdown(self, reason: str) -> None:
        if self.is_closed:
            return
        self._closed_reason = reason
        self.closed.set()
        for future in self._pending.values():
            if not future.done():
                future.set_exception(AcpConnectionClosed(reason))
        self._pending.clear()


async def _logged(method: str, coro: Awaitable[Any]) -> None:
    try:
        await coro
    except Exception as exc:
        logger.warning(
            "Notification handler failed", method_name=method, error=str(exc)
        )


def _error_body(code: int, message: str, data: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        body["data"] = data
    return body


__all__ = [
    "AcpRpcError",
    "INTERNAL_ERROR",
    "INVALID_PARAMS",
    "JsonRpcConnection",
    "METHOD_NOT_FOUND",
    "RpcMethodError",
]
