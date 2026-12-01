"""KT policy for agy's tool calls: the ``PreToolUse`` hook host and approvals.

KT tools reached through the bridge are auto-approved here, because
``execute_tool`` already runs KT's plugin chain on them. Every agy built-in
is checked by ``host.pre_tool_hook`` under the KT tool name it resembles,
and agy's permission requests become ``host.request_approval`` dialogs.
"""

import asyncio
import json
from typing import Any

from kohakuterrarium.utils.logging import get_logger

from kt_agy.acp.permissions import (
    REJECT_KINDS,
    PermissionOutcome,
    PermissionRequest,
    allow_once,
)
from kt_agy.creature.render import call_args, call_name, is_kt_tool
from kt_agy.workspace.hook_host import HookCall, HookDecision

logger = get_logger(__name__)

BUILTIN_TO_KT: dict[str, tuple[str, dict[str, str]]] = {
    "run_command": ("bash", {"CommandLine": "command"}),
    "read_file": ("read", {"Path": "path"}),
    "write_file": ("write", {"Path": "path", "Content": "content"}),
    "edit_file": ("edit", {"Path": "path", "Target": "old", "Replacement": "new"}),
}
DROPPED_ARGS = ("toolSummary",)
DETAIL_LIMIT = 4000


def kt_view(name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The KT tool name and arguments an agy built-in call resembles."""
    kt_name, renames = BUILTIN_TO_KT.get(name, (name, {}))
    view = {k: v for k, v in args.items() if k not in DROPPED_ARGS}
    for agy_key, kt_key in renames.items():
        if agy_key in view:
            view[kt_key] = view.pop(agy_key)
    return kt_name, view


def agy_overwrite(
    name: str, original: dict[str, Any], changed: dict[str, Any]
) -> dict[str, Any]:
    """The agy arguments a KT plugin changed, under agy's own key names."""
    _, renames = BUILTIN_TO_KT.get(name, (name, {}))
    back = {kt_key: agy_key for agy_key, kt_key in renames.items()}
    overwrite: dict[str, Any] = {}
    for key, value in changed.items():
        agy_key = back.get(key, key)
        if agy_key not in original and key not in back:
            continue
        if original.get(agy_key) != value:
            overwrite[agy_key] = value
    return overwrite


class CreatureHookHost:
    """Answers agy's ``PreToolUse`` hook for one creature."""

    def __init__(self, host: Any, creature_name: str = ""):
        self.host = host
        self.creature_name = creature_name

    async def pre_tool_use(self, call: HookCall) -> HookDecision:
        if is_kt_tool(call.tool_name):
            return HookDecision("auto_approve")
        kt_name, view = kt_view(call.tool_name, call.args)
        try:
            decision = await self.host.pre_tool_hook(kt_name, view)
        except Exception as exc:
            logger.warning(
                "KT policy check failed; the agy tool call is denied",
                creature=self.creature_name,
                tool_name=call.tool_name,
                error=str(exc),
            )
            return HookDecision("deny", reason=f"KT policy check failed: {exc}")
        match decision.action:
            case "deny":
                return HookDecision(
                    "deny", reason=decision.message or "Blocked by KT policy"
                )
            case "modify":
                overwrite = agy_overwrite(call.tool_name, call.args, decision.args)
                return HookDecision("allow", overwrite=overwrite or None)
        return HookDecision("allow")

    async def on_event(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {}


def _style(kind: str) -> str:
    if kind.startswith("allow"):
        return "primary"
    if kind in REJECT_KINDS:
        return "danger"
    return "secondary"


def approval_details(request: PermissionRequest) -> str:
    call = request.tool_call
    lines = [f"Tool: {call_name(call)} ({call.get('kind') or 'other'})"]
    args = call_args(call)
    if args:
        lines.append(json.dumps(args, ensure_ascii=False, indent=2, default=str))
    for location in call.get("locations") or []:
        if isinstance(location, dict) and location.get("path"):
            lines.append(f"Path: {location['path']}")
    text = "\n".join(lines)
    return text if len(text) <= DETAIL_LIMIT else text[:DETAIL_LIMIT] + "\n…"


class ApprovalBroker:
    """``session/request_permission`` handler backed by ``host.request_approval``.

    Without an answer the first reject option is chosen; :meth:`cancel_all`
    answers every open request with ``cancelled`` (used on interrupt).
    """

    def __init__(self, host: Any, timeout_s: float | None = None):
        self.host = host
        self.timeout_s = timeout_s
        self._open: set[asyncio.Task] = set()

    @property
    def pending(self) -> int:
        """Approval prompts still waiting for an answer."""
        return len(self._open)

    async def __call__(self, request: PermissionRequest) -> PermissionOutcome:
        if is_kt_tool(call_name(request.tool_call)):
            return await allow_once(request)
        if not request.options:
            return PermissionOutcome(None)
        reject = request.first(REJECT_KINDS)
        options = [
            {"id": o.option_id, "label": o.name or o.option_id, "style": _style(o.kind)}
            for o in request.options
        ]
        title = request.tool_call.get("title") or call_name(request.tool_call)
        ask = asyncio.ensure_future(
            self.host.request_approval(
                f"agy wants to run: {title}",
                approval_details(request),
                options,
                default=reject.option_id if reject else None,
                timeout_s=self.timeout_s,
            )
        )
        self._open.add(ask)
        try:
            choice = await asyncio.shield(ask)
        except asyncio.CancelledError:
            if not ask.cancelled():
                ask.cancel()
                raise
            return PermissionOutcome(None)
        finally:
            self._open.discard(ask)
        return PermissionOutcome(str(choice))

    def cancel_all(self) -> None:
        for task in list(self._open):
            task.cancel()
