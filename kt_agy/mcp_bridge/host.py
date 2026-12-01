"""The KT-side tool host the MCP bridge forwards to, and its value types.

agy decides when to call a tool; the host only executes the call KT-side and
returns the result, which goes back to agy through MCP.
"""

import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )

    def to_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }

    @classmethod
    def from_wire(cls, data: dict[str, Any]) -> "ToolSpec":
        schema = data.get("inputSchema")
        return cls(
            str(data["name"]),
            str(data.get("description", "")),
            (
                schema
                if isinstance(schema, dict)
                else {"type": "object", "properties": {}}
            ),
        )


@dataclass(frozen=True)
class TextPart:
    text: str


@dataclass(frozen=True)
class ImagePart:
    """An image; ``data`` is base64 text."""

    data: str
    mime_type: str = "image/png"

    @classmethod
    def from_bytes(cls, raw: bytes, mime_type: str = "image/png") -> "ImagePart":
        return cls(base64.b64encode(raw).decode("ascii"), mime_type)


@dataclass
class ToolResult:
    parts: list[TextPart | ImagePart] = field(default_factory=list)
    is_error: bool = False

    @classmethod
    def text(cls, text: str, is_error: bool = False) -> "ToolResult":
        return cls([TextPart(text)], is_error)

    def to_wire(self) -> dict[str, Any]:
        content: list[dict[str, Any]] = []
        for part in self.parts:
            if isinstance(part, ImagePart):
                content.append(
                    {"type": "image", "data": part.data, "mimeType": part.mime_type}
                )
            else:
                content.append({"type": "text", "text": part.text})
        return {"content": content, "isError": self.is_error}

    @classmethod
    def from_wire(cls, data: dict[str, Any]) -> "ToolResult":
        parts: list[TextPart | ImagePart] = []
        for item in data.get("content") or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "image":
                parts.append(
                    ImagePart(str(item.get("data", "")), str(item.get("mimeType", "")))
                )
            elif item.get("type") == "text":
                parts.append(TextPart(str(item.get("text", ""))))
        return cls(parts, bool(data.get("isError")))


@runtime_checkable
class ToolHost(Protocol):
    """What the KT side offers agy as MCP tools."""

    async def list_tools(self) -> list[ToolSpec]: ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult: ...


ToolFunction = Callable[[dict[str, Any]], Awaitable[ToolResult]]


class FunctionToolHost:
    """A ``ToolHost`` over plain async functions, for tests and small setups."""

    def __init__(self) -> None:
        self._tools: dict[str, tuple[ToolSpec, ToolFunction]] = {}

    def add(self, spec: ToolSpec, function: ToolFunction) -> None:
        self._tools[spec.name] = (spec, function)

    def remove(self, name: str) -> None:
        self._tools.pop(name, None)

    async def list_tools(self) -> list[ToolSpec]:
        return [spec for spec, _ in self._tools.values()]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        entry = self._tools.get(name)
        if entry is None:
            return ToolResult.text(f"Unknown tool: {name}", is_error=True)
        return await entry[1](arguments)
