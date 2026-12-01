"""The bridge ``ToolHost`` of an ``AgyCreature``: KT tools and sub-agents.

agy sees each KT tool as ``mcp_kt_<name>`` and each KT sub-agent as
``mcp_kt_subagent_<name>``. Calls run through the creature's host, so KT's
plugin chain, activity and session records apply. A cancelled MCP call
cancels the KT job.
"""

from typing import Any

from kohakuterrarium.external.types import ExternalTool

from kt_agy.creature.render import SUBAGENT_PREFIX, tool_result
from kt_agy.mcp_bridge.host import ToolResult, ToolSpec

TASK_SCHEMA = {
    "type": "object",
    "properties": {
        "task": {
            "type": "string",
            "description": "Complete, self-contained task description.",
        }
    },
    "required": ["task"],
}


def subagent_spec(agent: ExternalTool) -> ToolSpec:
    """A KT sub-agent offered as a tool that takes one ``task``."""
    description = (
        f"Delegate a task to the KohakuTerrarium sub-agent '{agent.name}' and "
        f"wait for its answer. {agent.description}".strip()
    )
    schema = (
        agent.parameters
        if "task" in agent.parameters.get("properties", {})
        else TASK_SCHEMA
    )
    return ToolSpec(f"{SUBAGENT_PREFIX}{agent.name}", description, schema)


class CreatureToolHost:
    """Lists and runs the creature's visible KT tools and sub-agents."""

    def __init__(self, host: Any):
        self.host = host

    def _catalog(self) -> tuple[list[ToolSpec], dict[str, str]]:
        specs = [
            ToolSpec(tool.name, tool.description, tool.parameters)
            for tool in self.host.tools()
        ]
        agents: dict[str, str] = {}
        for agent in self.host.subagents():
            spec = subagent_spec(agent)
            agents[spec.name] = agent.name
            specs.append(spec)
        return specs, agents

    def names(self) -> list[str]:
        """Every tool name offered, in listing order."""
        return [spec.name for spec in self._catalog()[0]]

    async def list_tools(self) -> list[ToolSpec]:
        return self._catalog()[0]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        _, agents = self._catalog()
        if name in agents:
            task = arguments.get("task")
            if not isinstance(task, str) or not task.strip():
                return ToolResult.text("A 'task' string is required.", is_error=True)
            return tool_result(await self.host.run_subagent(agents[name], task))
        return tool_result(await self.host.execute_tool(name, dict(arguments)))
