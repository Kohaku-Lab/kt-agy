"""One ACP session on a running ``agy acp``: its events, prompts and options."""

import asyncio
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from kt_agy.acp.content import ContentBlock, check_prompt, text_block
from kt_agy.acp.events import SessionEvent, TurnEnded

if TYPE_CHECKING:
    from kt_agy.acp.client import AcpClient


class AcpSession:
    """A session id plus the queue its ``session/update`` events land in.

    ``events()`` is the single consumer of that queue; ``stream()`` is the
    one-turn convenience built on it.
    """

    def __init__(self, client: "AcpClient", session_id: str):
        self.client = client
        self.session_id = session_id
        self.config_options: list[dict[str, Any]] = []
        self.modes: dict[str, Any] | None = None
        self.models: dict[str, Any] | None = None
        self.meta: dict[str, Any] = {}
        self.closed = False
        self._queue: asyncio.Queue[SessionEvent] = asyncio.Queue()

    def apply_result(self, result: Any) -> None:
        """Take ``configOptions`` / ``modes`` / ``models`` / ``_meta`` from an answer."""
        if not isinstance(result, dict):
            return
        if isinstance(result.get("configOptions"), list):
            self.config_options = result["configOptions"]
        if isinstance(result.get("modes"), dict):
            self.modes = result["modes"]
        if isinstance(result.get("models"), dict):
            self.models = result["models"]
        if isinstance(result.get("_meta"), dict):
            self.meta = result["_meta"]

    def push(self, event: SessionEvent) -> None:
        self._queue.put_nowait(event)

    def drain(self) -> list[SessionEvent]:
        """Every queued event, without waiting."""
        events = []
        while not self._queue.empty():
            events.append(self._queue.get_nowait())
        return events

    async def next_event(self, timeout: float | None = None) -> SessionEvent:
        if timeout is None:
            return await self._queue.get()
        return await asyncio.wait_for(self._queue.get(), timeout)

    def option(self, config_id: str) -> dict[str, Any] | None:
        for option in self.config_options:
            if option.get("id") == config_id:
                return option
        return None

    def option_value(self, config_id: str) -> Any:
        option = self.option(config_id)
        return option.get("currentValue") if option else None

    def option_values(self, config_id: str) -> list[str]:
        option = self.option(config_id) or {}
        values = []
        for entry in option.get("options") or []:
            if isinstance(entry, dict) and "value" in entry:
                values.append(str(entry["value"]))
            elif isinstance(entry, dict):
                for nested in entry.get("options") or []:
                    if isinstance(nested, dict) and "value" in nested:
                        values.append(str(nested["value"]))
        return values

    async def prompt(self, content: str | list[ContentBlock]) -> TurnEnded:
        """Send ``session/prompt`` and wait for its stop reason."""
        blocks = [text_block(content)] if isinstance(content, str) else content
        check_prompt(blocks, self.client.prompt_capabilities)
        result = await self.client.connection.request(
            "session/prompt", {"sessionId": self.session_id, "prompt": blocks}
        )
        result = result if isinstance(result, dict) else {}
        usage = result.get("usage")
        return TurnEnded(
            self.session_id,
            result,
            stop_reason=str(result.get("stopReason", "")),
            usage=usage if isinstance(usage, dict) else None,
        )

    async def stream(
        self, content: str | list[ContentBlock]
    ) -> AsyncIterator[SessionEvent]:
        """Run one prompt, yielding its updates and then its ``TurnEnded``."""
        task = asyncio.create_task(self.prompt(content))
        try:
            while not task.done():
                getter = asyncio.ensure_future(self._queue.get())
                await asyncio.wait({task, getter}, return_when=asyncio.FIRST_COMPLETED)
                if getter.done():
                    yield getter.result()
                else:
                    getter.cancel()
            for event in self.drain():
                yield event
            yield task.result()
        finally:
            if not task.done():
                task.cancel()

    async def cancel(self) -> None:
        """``session/cancel``: the running prompt ends with ``cancelled``."""
        await self.client.connection.notify(
            "session/cancel", {"sessionId": self.session_id}
        )

    async def set_config_option(self, config_id: str, value: Any) -> None:
        result = await self.client.connection.request(
            "session/set_config_option",
            {"sessionId": self.session_id, "configId": config_id, "value": value},
        )
        self.apply_result(result)

    async def set_mode(self, mode_id: str) -> None:
        await self.client.connection.request(
            "session/set_mode", {"sessionId": self.session_id, "modeId": mode_id}
        )

    async def close(self) -> None:
        """``session/close``; agy keeps the conversation for later load/resume."""
        if self.closed:
            return
        self.closed = True
        try:
            await self.client.connection.request(
                "session/close", {"sessionId": self.session_id}
            )
        finally:
            self.client.forget(self.session_id)
