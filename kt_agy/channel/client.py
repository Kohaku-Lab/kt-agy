"""Channel client used inside the helpers agy launches.

Stdlib only, so the per-tool-call hook command starts fast.
"""

import asyncio
import itertools
from pathlib import Path
from typing import Any

from kt_agy.channel.protocol import (
    AUTH_TIMEOUT,
    CONNECT_TIMEOUT,
    LINE_LIMIT,
    METHOD_CANCEL,
    ChannelInfo,
    decode,
    encode,
    read_info,
)
from kt_agy.errors import BridgeAuthError, BridgeError


class ChannelClient:
    """One authenticated connection to the KT side; requests may overlap."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._reader = reader
        self._writer = writer
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._lock = asyncio.Lock()
        self._read_task = asyncio.create_task(self._read_loop())

    @classmethod
    async def connect(cls, info: ChannelInfo, role: str) -> "ChannelClient":
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(info.host, info.port, limit=LINE_LIMIT),
                CONNECT_TIMEOUT,
            )
        except (OSError, asyncio.TimeoutError) as exc:
            reason = str(exc) or f"no answer in {CONNECT_TIMEOUT:g}s"
            raise BridgeError(f"KT is not reachable on the channel: {reason}") from exc
        writer.write(encode({"auth": info.token, "role": role}))
        await writer.drain()
        try:
            line = await asyncio.wait_for(reader.readline(), AUTH_TIMEOUT)
            reply = decode(line) if line else {}
        except (asyncio.TimeoutError, ValueError) as exc:
            writer.close()
            raise BridgeError(f"KT channel handshake failed: {exc}") from exc
        if reply.get("ok") is not True:
            writer.close()
            raise BridgeAuthError(
                str(reply.get("error") or "channel refused the token")
            )
        return cls(reader, writer)

    @classmethod
    async def connect_file(cls, path: Path, role: str) -> "ChannelClient":
        return await cls.connect(read_info(path), role)

    @property
    def closed(self) -> bool:
        return self._read_task.done()

    async def request(self, method: str, params: dict[str, Any]) -> Any:
        if self.closed:
            raise BridgeError("KT channel is closed")
        msg_id = next(self._ids)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = future
        try:
            async with self._lock:
                self._writer.write(
                    encode({"id": msg_id, "method": method, "params": params})
                )
                await self._writer.drain()
            return await future
        except asyncio.CancelledError:
            await self._send_cancel(msg_id)
            raise
        except (ConnectionError, RuntimeError) as exc:
            raise BridgeError(f"KT channel write failed: {exc}") from exc
        finally:
            self._pending.pop(msg_id, None)

    async def _send_cancel(self, msg_id: int) -> None:
        """Tell KT to stop request ``msg_id``; best effort."""
        if self.closed:
            return
        try:
            async with self._lock:
                self._writer.write(
                    encode({"method": METHOD_CANCEL, "params": {"id": msg_id}})
                )
                await self._writer.drain()
        except (ConnectionError, RuntimeError):
            pass

    async def close(self) -> None:
        self._read_task.cancel()
        try:
            self._writer.close()
            await self._writer.wait_closed()
        except (ConnectionError, OSError):
            pass
        self._fail("KT channel closed")

    async def _read_loop(self) -> None:
        try:
            while True:
                line = await self._reader.readline()
                if not line:
                    break
                try:
                    message = decode(line)
                except ValueError:
                    continue
                future = self._pending.get(message.get("id"))  # type: ignore[arg-type]
                if future is None or future.done():
                    continue
                error = message.get("error")
                if error is not None:
                    text = error.get("message") if isinstance(error, dict) else error
                    future.set_exception(BridgeError(str(text)))
                else:
                    future.set_result(message.get("result"))
        except (ConnectionError, ValueError):
            pass
        finally:
            self._fail("KT channel closed")

    def _fail(self, reason: str) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(BridgeError(reason))
