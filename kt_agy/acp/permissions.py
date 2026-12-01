"""``session/request_permission`` requests and the answers kt-agy gives."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

REJECT_KINDS = ("reject_once", "reject_always")
ALLOW_KINDS = ("allow_once", "allow_always")


@dataclass
class PermissionOption:
    option_id: str
    name: str
    kind: str


@dataclass
class PermissionRequest:
    session_id: str
    tool_call: dict[str, Any]
    options: list[PermissionOption]
    raw: dict[str, Any] = field(repr=False, default_factory=dict)

    @property
    def tool_call_id(self) -> str:
        return str(self.tool_call.get("toolCallId", ""))

    def first(self, kinds: tuple[str, ...]) -> PermissionOption | None:
        for kind in kinds:
            for option in self.options:
                if option.kind == kind:
                    return option
        return None


@dataclass
class PermissionOutcome:
    """``option_id`` set means selected; ``None`` means cancelled."""

    option_id: str | None = None

    def to_result(self) -> dict[str, Any]:
        if self.option_id is None:
            return {"outcome": {"outcome": "cancelled"}}
        return {"outcome": {"outcome": "selected", "optionId": self.option_id}}


PermissionHandler = Callable[[PermissionRequest], Awaitable[PermissionOutcome]]


def parse_request(params: Any) -> PermissionRequest:
    params = params if isinstance(params, dict) else {}
    options = [
        PermissionOption(
            str(item.get("optionId", "")),
            str(item.get("name", "")),
            str(item.get("kind", "")),
        )
        for item in params.get("options") or []
        if isinstance(item, dict)
    ]
    tool_call = params.get("toolCall")
    return PermissionRequest(
        session_id=str(params.get("sessionId", "")),
        tool_call=tool_call if isinstance(tool_call, dict) else {},
        options=options,
        raw=params,
    )


async def reject_all(request: PermissionRequest) -> PermissionOutcome:
    """The default handler: reject once, or cancel when no reject option exists."""
    option = request.first(REJECT_KINDS)
    return PermissionOutcome(option.option_id if option else None)


async def allow_once(request: PermissionRequest) -> PermissionOutcome:
    option = request.first(("allow_once",) + ALLOW_KINDS[1:])
    return PermissionOutcome(option.option_id if option else None)
