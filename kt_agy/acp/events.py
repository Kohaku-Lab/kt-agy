"""Typed ``session/update`` events and the parser that builds them.

Every event keeps the raw ``update`` object, so fields kt-agy does not model
are still reachable. Unknown variants become ``UnknownUpdate`` and are logged.
"""

from dataclasses import dataclass, field
from typing import Any

from kohakuterrarium.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class SessionEvent:
    session_id: str
    raw: dict[str, Any] = field(repr=False)

    @property
    def meta(self) -> dict[str, Any]:
        value = self.raw.get("_meta")
        return value if isinstance(value, dict) else {}


@dataclass
class _ContentChunk(SessionEvent):
    content: dict[str, Any] = field(default_factory=dict)
    message_id: str | None = None

    @property
    def text(self) -> str:
        if self.content.get("type") == "text":
            return str(self.content.get("text", ""))
        return ""


@dataclass
class AgentMessageChunk(_ContentChunk):
    """Streamed reply content (usually text)."""


@dataclass
class AgentThoughtChunk(_ContentChunk):
    """Streamed reasoning text."""


@dataclass
class UserMessageChunk(_ContentChunk):
    """A user message, as replayed by ``session/load``."""


@dataclass
class ToolCall(SessionEvent):
    tool_call_id: str = ""
    title: str = ""
    kind: str | None = None
    status: str | None = None
    raw_input: Any = None
    raw_output: Any = None
    content: list[dict[str, Any]] = field(default_factory=list)
    locations: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ToolCallUpdate(SessionEvent):
    """Changed fields of a tool call; ``None`` means unchanged."""

    tool_call_id: str = ""
    title: str | None = None
    kind: str | None = None
    status: str | None = None
    raw_input: Any = None
    raw_output: Any = None
    content: list[dict[str, Any]] | None = None
    locations: list[dict[str, Any]] | None = None


@dataclass
class Plan(SessionEvent):
    entries: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class UsageUpdate(SessionEvent):
    """Context use: ``used`` of ``size`` tokens, plus optional ``cost``."""

    used: int | None = None
    size: int | None = None
    cost: dict[str, Any] | None = None


@dataclass
class AvailableCommandsUpdate(SessionEvent):
    commands: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ConfigOptionUpdate(SessionEvent):
    config_options: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CurrentModeUpdate(SessionEvent):
    mode_id: str = ""


@dataclass
class SessionInfoUpdate(SessionEvent):
    title: str | None = None
    updated_at: str | None = None


@dataclass
class UnknownUpdate(SessionEvent):
    kind: str = ""


@dataclass
class TurnEnded(SessionEvent):
    """Not an ACP update: the answer to ``session/prompt``."""

    stop_reason: str = ""
    usage: dict[str, Any] | None = None


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) else None


def _list(value: Any) -> list[dict[str, Any]]:
    return (
        [item for item in value if isinstance(item, dict)]
        if isinstance(value, list)
        else []
    )


def _chunk(cls: type, session_id: str, update: dict[str, Any]) -> _ContentChunk:
    content = update.get("content")
    return cls(
        session_id,
        update,
        content=content if isinstance(content, dict) else {},
        message_id=update.get("messageId"),
    )


def parse_update(params: Any) -> SessionEvent | None:
    """The typed event for one ``session/update`` notification's params."""
    if not isinstance(params, dict) or not isinstance(params.get("update"), dict):
        logger.warning("Malformed session/update", params=str(params)[:200])
        return None
    session_id = str(params.get("sessionId", ""))
    update: dict[str, Any] = params["update"]
    kind = str(update.get("sessionUpdate", ""))
    match kind:
        case "agent_message_chunk":
            return _chunk(AgentMessageChunk, session_id, update)
        case "agent_thought_chunk":
            return _chunk(AgentThoughtChunk, session_id, update)
        case "user_message_chunk":
            return _chunk(UserMessageChunk, session_id, update)
        case "tool_call":
            return ToolCall(
                session_id,
                update,
                tool_call_id=str(update.get("toolCallId", "")),
                title=str(update.get("title", "")),
                kind=update.get("kind"),
                status=update.get("status"),
                raw_input=update.get("rawInput"),
                raw_output=update.get("rawOutput"),
                content=_list(update.get("content")),
                locations=_list(update.get("locations")),
            )
        case "tool_call_update":
            return ToolCallUpdate(
                session_id,
                update,
                tool_call_id=str(update.get("toolCallId", "")),
                title=update.get("title"),
                kind=update.get("kind"),
                status=update.get("status"),
                raw_input=update.get("rawInput"),
                raw_output=update.get("rawOutput"),
                content=_list(update["content"]) if "content" in update else None,
                locations=(
                    _list(update["locations"]) if "locations" in update else None
                ),
            )
        case "plan":
            return Plan(session_id, update, entries=_list(update.get("entries")))
        case "usage_update":
            cost = update.get("cost")
            return UsageUpdate(
                session_id,
                update,
                used=_int(update.get("used")),
                size=_int(update.get("size")),
                cost=cost if isinstance(cost, dict) else None,
            )
        case "available_commands_update":
            return AvailableCommandsUpdate(
                session_id, update, commands=_list(update.get("availableCommands"))
            )
        case "config_option_update":
            return ConfigOptionUpdate(
                session_id, update, config_options=_list(update.get("configOptions"))
            )
        case "current_mode_update":
            return CurrentModeUpdate(
                session_id, update, mode_id=str(update.get("currentModeId", ""))
            )
        case "session_info_update":
            return SessionInfoUpdate(
                session_id,
                update,
                title=update.get("title"),
                updated_at=update.get("updatedAt"),
            )
    logger.info("Unknown session/update variant", kind=kind)
    return UnknownUpdate(session_id, update, kind=kind)
