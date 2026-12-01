"""Turns of an ``AgyCreature``: prompt, steer, interrupt, and update mapping.

A turn is one or more ``session/prompt`` requests on the agy session. A
prompt sent while a turn runs steers it: agy answers the earlier request with
an early ``end_turn`` and continues under the new one. The turn therefore
ends only when the most recent request answers; earlier answers are ignored.
"""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from kohakuterrarium.external.types import ExternalInput
from kohakuterrarium.utils.logging import get_logger

from kt_agy.acp import events as ev
from kt_agy.acp.content import ContentBlock
from kt_agy.acp.session import AcpSession
from kt_agy.creature.render import (
    agent_error,
    call_args,
    call_error,
    call_name,
    call_output,
    is_kt_tool,
    plan_text,
    prompt_blocks,
    stop_reason,
    turn_usage,
)
from kt_agy.errors import AcpConnectionClosed, AgyError

logger = get_logger(__name__)

CANCEL_GRACE = 15.0
TERMINAL = ("completed", "failed")


class AgyTurnError(AgyError):
    """Input cannot be delivered to agy (no turn runs, or it already ended)."""


@dataclass
class AgyTurn:
    """Bookkeeping of one running KT turn on the agy session."""

    session: AcpSession
    requests: list[asyncio.Task] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    finished: bool = False
    cancel_at: float | None = None
    text: list[str] = field(default_factory=list)
    calls: dict[str, str] = field(default_factory=dict)
    status: dict[str, str] = field(default_factory=dict)
    kt_calls: set[str] = field(default_factory=set)
    tool_calls: bool = False
    used: int | None = None
    size: int | None = None


def _retrieve(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()


class AgyTurnMixin:
    """``run_turn`` / ``steer`` / ``interrupt_turn`` over the agy session."""

    host: Any
    config: Any
    _agy_client: Any
    _agy_approvals: Any
    _agy_ensure: Any
    _agy_stop_process: Any
    _agy_lock: Any

    def _init_agy_turn_state(self) -> None:
        self._agy_turn: AgyTurn | None = None
        self._agy_last_usage: dict[str, Any] = {}

    def _agy_blocks(self, inputs: list[ExternalInput]) -> list[ContentBlock]:
        client = self._agy_client
        images = self.supports("images") and bool(
            client is not None and client.prompt_capabilities.get("image")
        )
        return prompt_blocks(inputs, images)

    def _agy_send(self, turn: AgyTurn, blocks: list[ContentBlock]) -> None:
        task = asyncio.ensure_future(turn.session.prompt(blocks))
        task.add_done_callback(_retrieve)
        turn.requests.append(task)
        turn.changed.set()

    async def run_turn(self, inputs: list[ExternalInput]) -> None:
        try:
            session = await self._agy_ensure()
        except AgyError as exc:
            await self.host.end_turn("error", str(exc))
            return
        for event in session.drain():
            if isinstance(event, ev.ConfigOptionUpdate):
                session.config_options = event.config_options
        turn = AgyTurn(session)
        self._agy_turn = turn
        try:
            self._agy_send(turn, self._agy_blocks(inputs))
            await self._agy_pump(turn)
        except asyncio.CancelledError:
            await asyncio.shield(self._agy_cancel_quietly(session))
            raise
        finally:
            turn.finished = True
            self._agy_turn = None
            if self._agy_approvals is not None:
                self._agy_approvals.cancel_all()
            for task in turn.requests:
                if not task.done():
                    task.cancel()

    async def steer(self, inputs: list[ExternalInput]) -> None:
        """Send ``inputs`` as a new prompt into the running agy turn.

        Raises:
            AgyTurnError: No turn runs, or it is ending; the input waits.
        """
        turn = self._agy_turn
        if turn is None:
            raise AgyTurnError("No agy turn is running")
        blocks = self._agy_blocks(inputs)
        async with turn.lock:
            if turn.finished or turn.cancel_at is not None:
                raise AgyTurnError("The agy turn is ending")
            self._agy_send(turn, blocks)

    async def interrupt_turn(self) -> None:
        """``session/cancel`` the running turn and drop open approvals."""
        if self._agy_approvals is not None:
            self._agy_approvals.cancel_all()
        turn = self._agy_turn
        if turn is None or turn.finished:
            return
        if turn.cancel_at is None:
            turn.cancel_at = time.monotonic()
        turn.changed.set()
        await turn.session.cancel()

    async def _agy_cancel_quietly(self, session: AcpSession) -> None:
        try:
            await asyncio.wait_for(session.cancel(), 2.0)
        except Exception as exc:
            logger.debug("agy cancel failed", error=str(exc))

    async def _agy_pump(self, turn: AgyTurn) -> None:
        """Map updates until the latest request answers, then end the turn."""
        getter: asyncio.Future | None = None
        try:
            while True:
                latest = turn.requests[-1]
                if getter is None:
                    getter = asyncio.ensure_future(turn.session.next_event())
                waiter = asyncio.ensure_future(turn.changed.wait())
                timeout = None
                if turn.cancel_at is not None:
                    timeout = max(0.0, turn.cancel_at + CANCEL_GRACE - time.monotonic())
                done, _ = await asyncio.wait(
                    {latest, getter, waiter},
                    timeout=timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                waiter.cancel()
                turn.changed.clear()
                if getter.done():
                    event, getter = getter.result(), None
                    await self._agy_handle(turn, event)
                    continue
                if not done:
                    await self._agy_cancel_timed_out(turn)
                    return
                if latest.done():
                    async with turn.lock:
                        if turn.requests[-1] is not latest:
                            continue
                        if self._agy_steer_refused(turn, latest):
                            turn.requests.pop()
                            continue
                        turn.finished = True
                    break
        finally:
            if getter is not None and not getter.done():
                getter.cancel()
        for event in turn.session.drain():
            await self._agy_handle(turn, event)
        await self._agy_finish(turn, turn.requests[-1])

    def _agy_steer_refused(self, turn: AgyTurn, latest: asyncio.Task) -> bool:
        """Whether ``latest`` is a steer agy refused while an earlier request runs."""
        if latest.cancelled() or latest.exception() is None:
            return False
        if isinstance(latest.exception(), AcpConnectionClosed):
            return False
        if not any(not task.done() for task in turn.requests[:-1]):
            return False
        logger.warning(
            "agy refused a steering prompt; the running turn continues",
            creature=self.config.name,
            error=str(latest.exception()),
        )
        return True

    async def _agy_cancel_timed_out(self, turn: AgyTurn) -> None:
        logger.warning(
            "agy did not stop after session/cancel; restarting it",
            creature=self.config.name,
        )
        turn.finished = True
        async with self._agy_lock:
            await self._agy_stop_process()
        await self.host.end_turn("interrupted")

    async def _agy_finish(self, turn: AgyTurn, latest: asyncio.Task) -> None:
        try:
            ended: ev.TurnEnded = latest.result()
        except AcpConnectionClosed as exc:
            if turn.cancel_at is not None:
                await self.host.end_turn("interrupted")
                return
            await self.host.end_turn("error", f"agy acp stopped: {exc}")
            return
        except AgyError as exc:
            await self.host.end_turn("error", str(exc))
            return
        usage = turn_usage(ended.usage, turn.used, turn.size)
        if usage:
            self._agy_last_usage = usage
            await self.host.emit_usage(usage)
        reason = stop_reason(ended.stop_reason)
        if turn.cancel_at is not None and reason == "done":
            reason = "interrupted"
        error = (
            agent_error("".join(turn.text), turn.tool_calls)
            if reason == "done"
            else None
        )
        if error:
            await self.host.end_turn("error", f"agy reported an agent error: {error}")
            return
        await self.host.end_turn(reason)

    async def _agy_handle(self, turn: AgyTurn, event: ev.SessionEvent) -> None:
        host = self.host
        match event:
            case ev.AgentMessageChunk():
                content = event.content
                if content.get("type") == "image" and content.get("data"):
                    mime = content.get("mimeType") or "image/png"
                    await host.emit_image(f"data:{mime};base64,{content['data']}")
                elif event.text:
                    turn.text.append(event.text)
                    await host.emit_text(event.text)
            case ev.AgentThoughtChunk():
                if event.text:
                    await host.emit_thought(event.text)
            case ev.ToolCall() | ev.ToolCallUpdate():
                await self._agy_tool_event(turn, event)
            case ev.Plan():
                text = plan_text(event.entries)
                if text:
                    await host.emit_thought(text)
            case ev.UsageUpdate():
                turn.used = event.used if event.used is not None else turn.used
                turn.size = event.size or turn.size
                self._agy_last_usage = dict(
                    self._agy_last_usage,
                    **turn_usage(None, turn.used, turn.size),
                )
            case ev.ConfigOptionUpdate():
                turn.session.config_options = event.config_options
            case _:
                return

    async def _agy_tool_event(
        self, turn: AgyTurn, event: ev.ToolCall | ev.ToolCallUpdate
    ) -> None:
        """Report an agy built-in tool call as KT tool activity."""
        call_id = event.tool_call_id
        raw = event.raw
        turn.tool_calls = True
        if call_id in turn.kt_calls or is_kt_tool(call_name(raw)):
            turn.kt_calls.add(call_id)
            return
        host = self.host
        name = turn.calls.get(call_id) or call_name(raw)
        status = event.status or turn.status.get(call_id, "")
        if call_id not in turn.calls:
            turn.calls[call_id] = name
            await host.emit_activity(
                "tool_start", {"id": call_id, "name": name, "args": call_args(raw)}
            )
            if status not in TERMINAL:
                turn.status[call_id] = status
                return
        if status == turn.status.get(call_id) or turn.status.get(call_id) in TERMINAL:
            return
        turn.status[call_id] = status
        match status:
            case "completed":
                await host.emit_activity(
                    "tool_done",
                    {"id": call_id, "name": name, "output": call_output(raw)},
                )
            case "failed":
                await host.emit_activity(
                    "tool_error",
                    {"id": call_id, "name": name, "error": call_error(raw)},
                )
            case _ if status:
                await host.emit_activity(
                    "tool_update", {"id": call_id, "name": name, "detail": status}
                )
