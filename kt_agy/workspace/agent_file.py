"""Custom agent files (``agents/<name>.md``): YAML frontmatter plus prompt body."""

import json
import re
from dataclasses import dataclass, field
from typing import Any

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


@dataclass
class AgentSpec:
    """One agy custom agent; ``tools=None`` leaves the allow-list out."""

    name: str
    description: str
    prompt: str
    tools: list[str] | None = None
    model: str | None = None
    main_agent: bool = True
    subagent: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not NAME_RE.match(self.name):
            raise ValueError(f"Invalid agy agent name: {self.name!r}")

    def frontmatter(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "description": self.description}
        if self.tools is not None:
            data["tools"] = list(self.tools)
        if self.model:
            data["model"] = self.model
        data["mainAgent"] = self.main_agent
        data["subagent"] = self.subagent
        data.update(self.extra)
        return data

    def render(self) -> str:
        return f"---\n{to_yaml(self.frontmatter())}---\n\n{self.prompt.strip()}\n"


def _scalar(value: Any) -> str:
    """A YAML scalar; JSON strings and literals are valid YAML."""
    return json.dumps(value, ensure_ascii=False)


def to_yaml(data: dict[str, Any], indent: int = 0) -> str:
    """Block YAML for nested dicts, lists and JSON-like scalars."""
    pad = " " * indent
    lines: list[str] = []
    for key, value in data.items():
        if isinstance(value, dict):
            if value:
                lines.append(f"{pad}{key}:")
                lines.append(to_yaml(value, indent + 2).rstrip("\n"))
            else:
                lines.append(f"{pad}{key}: {{}}")
        elif isinstance(value, list):
            if not value:
                lines.append(f"{pad}{key}: []")
                continue
            lines.append(f"{pad}{key}:")
            for item in value:
                if isinstance(item, dict):
                    body = to_yaml(item, indent + 4).rstrip("\n")
                    lines.append(f"{pad}  - " + body.lstrip())
                else:
                    lines.append(f"{pad}  - {_scalar(item)}")
        else:
            lines.append(f"{pad}{key}: {_scalar(value)}")
    return "\n".join(lines) + "\n"
