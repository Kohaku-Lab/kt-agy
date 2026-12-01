"""``kt_agy/creature/tools.py``: KT tools and sub-agents served to agy."""

from kohakuterrarium.core.config.types import SubAgentConfigItem
from kohakuterrarium.external.types import ExternalTool

from kt_agy.creature.render import SUBAGENT_PREFIX
from kt_agy.creature.tools import TASK_SCHEMA, CreatureToolHost, subagent_spec

from agy_helpers import build_agy


def test_subagent_spec_names_and_schema():
    spec = subagent_spec(ExternalTool("explore", "Looks around.", {"type": "object"}))
    assert spec.name == f"{SUBAGENT_PREFIX}explore"
    assert "sub-agent 'explore'" in spec.description
    assert spec.description.endswith("Looks around.")
    assert spec.input_schema == TASK_SCHEMA
    own = {"type": "object", "properties": {"task": {"type": "string"}}}
    assert subagent_spec(ExternalTool("x", "", own)).input_schema == own


async def test_lists_and_runs_kt_tools_and_subagents(agy, tmp_path):
    creature, out = build_agy(tmp_path, subagents=[SubAgentConfigItem(name="explore")])
    (tmp_path / "ws" / "notes.txt").write_text("hi")
    host = CreatureToolHost(creature.host)
    names = host.names()
    assert {"glob", "bash", "subagent_explore"} <= set(names)
    specs = {spec.name: spec for spec in await host.list_tools()}
    assert "run_in_background" not in str(specs["bash"].input_schema)
    assert specs["subagent_explore"].input_schema["required"] == ["task"]

    result = await host.call_tool("glob", {"pattern": "*.txt"})
    assert not result.is_error and "notes.txt" in result.parts[0].text
    assert [m["tool_name"] for m in out.of("tool_start")] == ["glob"]

    missing = await host.call_tool("nope", {})
    assert missing.is_error and "not available" in missing.parts[0].text

    no_task = await host.call_tool("subagent_explore", {"task": " "})
    assert no_task.is_error and "'task'" in no_task.parts[0].text

    inherited = await host.call_tool("subagent_explore", {"task": "look"})
    assert inherited.is_error
