"""Pure translations between KT values and agy ACP values for ``AgyCreature``."""

import difflib
import json
import re
from typing import Any

from kohakuterrarium.external.types import ExternalInput, ExternalToolResult
from kohakuterrarium.llm.message import ImagePart as KtImagePart

from kt_agy.acp.content import ContentBlock, image_from_data_url, text_block
from kt_agy.errors import AcpCapabilityError
from kt_agy.mcp_bridge.host import ImagePart, TextPart, ToolResult

KT_SERVER = "kt"
KT_TOOL_PREFIX = f"mcp_{KT_SERVER}_"
SUBAGENT_PREFIX = "subagent_"
OUTPUT_LIMIT = 20000

AGENT_ERROR_MARKERS = (
    re.compile(r"failed to construct executor", re.IGNORECASE),
    re.compile(r"not found in registry", re.IGNORECASE),
)

STOP_REASONS = {
    "end_turn": "done",
    "cancelled": "interrupted",
    "max_tokens": "max_tokens",
    "max_turn_requests": "max_turn_requests",
    "refusal": "refusal",
}


def input_text(item: ExternalInput) -> str:
    """The text agy reads for one input, prefixed with where it came from."""
    match item.kind:
        case "user_input":
            return item.text
        case "channel_message":
            channel = item.channel or "?"
            sender = item.sender or item.source or "unknown"
            return f"[Channel '{channel}' from {sender}]: {item.text}"
        case "trigger":
            label = f"Trigger {item.source}" if item.source else "Trigger"
            return f"[{label}]: {item.text}"
    origin = f" from {item.source}" if item.source else ""
    return f"[{item.kind}{origin}]: {item.text}"


def image_blocks(images: tuple[KtImagePart, ...]) -> tuple[list[ContentBlock], str]:
    """Image blocks for ``data:`` images plus a note for the ones agy cannot get."""
    blocks: list[ContentBlock] = []
    skipped: list[str] = []
    for image in images:
        try:
            blocks.append(image_from_data_url(image.url))
        except AcpCapabilityError:
            skipped.append(image.source_name or image.url[:80])
    note = f"[images not attached: {', '.join(skipped)}]" if skipped else ""
    return blocks, note


def prompt_blocks(inputs: list[ExternalInput], images: bool) -> list[ContentBlock]:
    """ACP prompt content for a list of inputs."""
    blocks: list[ContentBlock] = []
    for item in inputs:
        text = input_text(item)
        pictures: list[ContentBlock] = []
        if images and item.images:
            pictures, note = image_blocks(item.images)
            text = f"{text}\n{note}" if note else text
        if text:
            blocks.append(text_block(text))
        blocks.extend(pictures)
    return blocks or [text_block("")]


def tool_result(result: ExternalToolResult) -> ToolResult:
    """A KT tool / sub-agent result as an MCP bridge result."""
    parts: list[TextPart | ImagePart] = []
    if result.text:
        parts.append(TextPart(result.text))
    for image in result.images:
        head, sep, data = image.url.partition(",")
        if sep and head.startswith("data:") and ";base64" in head:
            parts.append(ImagePart(data, head[5:].split(";", 1)[0] or "image/png"))
        else:
            parts.append(TextPart(f"[image: {image.source_name or image.url[:200]}]"))
    if not parts:
        parts.append(TextPart("(no output)"))
    return ToolResult(parts, result.is_error)


def call_name(raw: dict[str, Any]) -> str:
    """The agy tool name of a ``tool_call`` / ``tool_call_update``."""
    return str(raw.get("name") or raw.get("title") or "tool")


def is_kt_tool(name: str) -> bool:
    """Whether an agy tool name is a KT tool served by the bridge."""
    return name.startswith(KT_TOOL_PREFIX)


def call_args(raw: dict[str, Any]) -> dict[str, Any]:
    args = raw.get("rawInput")
    if not isinstance(args, dict):
        args = raw.get("args")
    if not isinstance(args, dict):
        return {"title": str(raw.get("title") or "")}
    return {k: v for k, v in args.items() if k != "toolSummary"}


def _diff_text(item: dict[str, Any]) -> str:
    path = str(item.get("path") or "")
    old = str(item.get("oldText") or "")
    new = str(item.get("newText") or "")
    lines = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{path}" if old else "/dev/null",
        tofile=f"b/{path}",
    )
    return "".join(lines)


def call_output(raw: dict[str, Any]) -> str:
    """Readable output of a finished agy tool call: text, command output, diffs."""
    pieces: list[str] = []
    output = raw.get("rawOutput")
    if isinstance(output, dict) and isinstance(output.get("output"), str):
        pieces.append(output["output"])
    elif isinstance(output, str) and output:
        pieces.append(output)
    for item in raw.get("content") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "diff":
            pieces.append(_diff_text(item))
        elif item.get("type") == "content" and not pieces:
            inner = item.get("content")
            if isinstance(inner, dict) and inner.get("type") == "text":
                pieces.append(str(inner.get("text", "")))
    if not pieces and isinstance(output, (dict, list)) and output:
        pieces.append(json.dumps(output, ensure_ascii=False))
    text = "\n".join(p for p in pieces if p)
    return text if len(text) <= OUTPUT_LIMIT else text[:OUTPUT_LIMIT] + "\n[truncated]"


def call_error(raw: dict[str, Any]) -> str:
    """The failure message of a failed agy tool call."""
    output = raw.get("rawOutput")
    if isinstance(output, dict):
        for key in ("error", "message", "output"):
            if output.get(key):
                return str(output[key])
    return call_output(raw) or "failed"


def plan_text(entries: list[dict[str, Any]]) -> str:
    lines = [
        f"- [{entry.get('status', 'pending')}] {entry.get('content', '')}"
        for entry in entries
    ]
    return "Plan:\n" + "\n".join(lines) + "\n" if lines else ""


def turn_usage(
    prompt_usage: dict[str, Any] | None, used: int | None, size: int | None
) -> dict[str, Any]:
    """``emit_usage`` keys from the prompt result usage and the last usage_update."""
    usage: dict[str, Any] = {}
    keys = {
        "inputTokens": "prompt_tokens",
        "outputTokens": "completion_tokens",
        "cachedReadTokens": "cached_tokens",
        "cachedWriteTokens": "cache_creation_input_tokens",
        "thoughtTokens": "reasoning_tokens",
        "totalTokens": "total_tokens",
    }
    for source, target in keys.items():
        value = (prompt_usage or {}).get(source)
        if isinstance(value, (int, float)):
            usage[target] = int(value)
    if used is not None:
        usage["context_used"] = used
    if size:
        usage["context_size"] = size
    return usage


def agent_error(text: str, had_tool_calls: bool) -> str | None:
    """The agy agent error a turn's whole text reports, if it is one.

    agy delivers some agent failures (a broken custom agent, an unknown tool)
    as plain message text followed by ``end_turn``.
    """
    stripped = text.strip()
    if not stripped or had_tool_calls or len(stripped) > 2000:
        return None
    if any(marker.search(stripped) for marker in AGENT_ERROR_MARKERS):
        return stripped
    return None


def stop_reason(raw: str) -> str:
    return STOP_REASONS.get(raw, raw or "done")
