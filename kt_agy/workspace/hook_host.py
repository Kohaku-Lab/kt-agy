"""The KT-side hook host that agy's ``PreToolUse`` hook asks, and its answers."""

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

DECISIONS = (
    "allow",
    "auto_approve",
    "deny",
    "ask",
    "force_ask",
    "deny_unless_prior_grant",
)


@dataclass
class HookDecision:
    """A ``PreToolUse`` answer; ``overwrite`` is merged into the tool args."""

    decision: str = "allow"
    reason: str | None = None
    overwrite: dict[str, Any] | None = None
    permission_overrides: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.decision not in DECISIONS:
            raise ValueError(f"Unknown PreToolUse decision: {self.decision}")

    def to_wire(self) -> dict[str, Any]:
        out: dict[str, Any] = {"decision": self.decision}
        if self.reason:
            out["reason"] = self.reason
        if self.overwrite:
            out["overwrite"] = self.overwrite
        if self.permission_overrides:
            out["permissionOverrides"] = list(self.permission_overrides)
        return out


@dataclass(frozen=True)
class HookCall:
    """The tool call a ``PreToolUse`` hook was fired for."""

    tool_name: str
    args: dict[str, Any]
    call_id: str
    conversation_id: str
    payload: dict[str, Any]

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "HookCall":
        call = payload.get("toolCall")
        call = call if isinstance(call, dict) else {}
        args = call.get("args")
        return cls(
            tool_name=str(call.get("name", "")),
            args=args if isinstance(args, dict) else {},
            call_id=str(call.get("id", "")),
            conversation_id=str(payload.get("conversationId", "")),
            payload=payload,
        )


@runtime_checkable
class HookHost(Protocol):
    """What the KT side answers for agy's hook events."""

    async def pre_tool_use(self, call: HookCall) -> HookDecision: ...

    async def on_event(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Any other hook event; the returned dict is the hook's stdout."""
        ...


class AllowAllHookHost:
    """A ``HookHost`` that allows every call and ignores other events."""

    async def pre_tool_use(self, call: HookCall) -> HookDecision:
        return HookDecision("allow")

    async def on_event(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {}
