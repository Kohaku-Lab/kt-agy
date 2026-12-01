"""Builders for ``AgyCreature`` tests: a real creature over the fake agy."""

import asyncio
import json
from pathlib import Path
from typing import Any

from kohakuterrarium.builtins.inputs.none import NoneInput
from kohakuterrarium.core.agent import Agent
from kohakuterrarium.core.config.types import AgentConfig, ToolConfigItem
from kohakuterrarium.llm.profiles.resolve import LLMPreset, save_profile
from kohakuterrarium.modules.output.event import UIReply
from kohakuterrarium.testing.output import OutputRecorder

MODEL = "agy/gemini-4-hydrogen"


def plain_model(model: str = "gemini-4-hydrogen") -> str:
    """Save a user preset of ``model`` with no variants; returns its selector."""
    save_profile(LLMPreset(name=f"plain-{model}", provider="agy", model=model))
    return f"agy/plain-{model}"


class MetaRecorder(OutputRecorder):
    """OutputRecorder that also keeps activity metadata."""

    def __init__(self) -> None:
        super().__init__()
        self.meta: list[tuple[str, dict]] = []

    def on_activity_with_metadata(
        self, activity_type: str, detail: str, metadata: dict
    ) -> None:
        self.on_activity(activity_type, detail)
        self.meta.append((activity_type, dict(metadata)))

    def of(self, activity_type: str) -> list[dict]:
        return [m for t, m in self.meta if t == activity_type]


def agy_config(
    tmp_path: Path,
    *,
    name: str = "agyc",
    tools: tuple[str, ...] = ("glob", "bash"),
    extra_body: dict[str, Any] | None = None,
    system_prompt: str = "You are {{ agent_name }}.",
    **kwargs: Any,
) -> AgentConfig:
    return AgentConfig(
        name=name,
        system_prompt=system_prompt,
        agent_path=tmp_path,
        llm_profile=kwargs.pop("llm_profile", MODEL),
        extra_body=dict(extra_body or {}),
        tools=[ToolConfigItem(name=t, type="builtin") for t in tools],
        **kwargs,
    )


def build_agy(
    tmp_path: Path, *, plugins: list | None = None, **kwargs: Any
) -> tuple[Any, MetaRecorder]:
    """An ``AgyCreature`` in ``tmp_path/ws`` with a metadata-capturing output."""
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    out = MetaRecorder()
    creature = Agent(
        agy_config(tmp_path, **kwargs),
        input_module=NoneInput(),
        output_module=out,
        pwd=str(workspace),
        plugins=plugins,
    )
    return creature, out


async def until(condition, *, timeout: float = 20.0) -> None:
    """Wait until ``condition()`` holds (bounded)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition was not reached")
        await asyncio.sleep(0.02)


def answer(creature: Any, action: str) -> None:
    """Reply to the pending confirm dialog like a UI would."""
    widgets = creature.output_router.widgets
    event_id = next(iter(widgets.pending_replies))
    creature.output_router.submit_reply(UIReply(event_id=event_id, action_id=action))


def sent(fake_agy: Any, method: str) -> list[dict]:
    """Params of every ``method`` request the fake agy received."""
    return [m.get("params", {}) for m in fake_agy.received(method)]


def argv_lines(fake_agy: Any) -> list[list[str]]:
    if not fake_agy.log.exists():
        return []
    rows = [json.loads(line) for line in fake_agy.log.read_text().splitlines()]
    return [row["argv"] for row in rows if "argv" in row]
