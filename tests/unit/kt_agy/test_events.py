"""parse_update for every session/update variant agy sends (shapes from agy 1.5.20)."""

from kt_agy.acp import events as ev


def parse(update: dict) -> ev.SessionEvent:
    event = ev.parse_update({"sessionId": "s", "update": update})
    assert event is not None
    assert event.session_id == "s"
    return event


def test_content_chunks():
    text = {"type": "text", "text": "hi"}
    msg = parse(
        {"sessionUpdate": "agent_message_chunk", "content": text, "messageId": "m"}
    )
    assert isinstance(msg, ev.AgentMessageChunk)
    assert (msg.text, msg.message_id) == ("hi", "m")
    assert isinstance(
        parse({"sessionUpdate": "agent_thought_chunk", "content": text}),
        ev.AgentThoughtChunk,
    )
    assert isinstance(
        parse({"sessionUpdate": "user_message_chunk", "content": text}),
        ev.UserMessageChunk,
    )
    image = parse(
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "image"}}
    )
    assert image.text == ""


def test_tool_call_and_update_as_agy_sends_them():
    call = parse(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call_1",
            "name": "mcp_kt_weather",
            "args": {"city": "Kyoto"},
            "status": "in_progress",
            "kind": "other",
            "title": "Run mcp_kt_weather",
            "rawInput": {"city": "Kyoto", "toolSummary": "x"},
            "locations": [{"path": "/a"}, "junk"],
        }
    )
    assert isinstance(call, ev.ToolCall)
    assert (call.tool_call_id, call.title, call.kind, call.status) == (
        "call_1",
        "Run mcp_kt_weather",
        "other",
        "in_progress",
    )
    assert call.raw_input["city"] == "Kyoto"
    assert call.locations == [{"path": "/a"}]
    assert call.raw["name"] == "mcp_kt_weather"
    upd = parse(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "call_1",
            "status": "completed",
            "rawOutput": "17C",
            "content": [
                {"type": "content", "content": {"type": "text", "text": "17C"}}
            ],
        }
    )
    assert isinstance(upd, ev.ToolCallUpdate)
    assert (upd.status, upd.raw_output, upd.title, upd.locations) == (
        "completed",
        "17C",
        None,
        None,
    )
    assert upd.content[0]["content"]["text"] == "17C"


def test_usage_plan_commands_options_mode_info():
    usage = parse({"sessionUpdate": "usage_update", "used": 10653, "size": 1048576})
    assert (usage.used, usage.size, usage.cost) == (10653, 1048576, None)
    plan = parse(
        {"sessionUpdate": "plan", "entries": [{"content": "a", "status": "pending"}]}
    )
    assert plan.entries[0]["content"] == "a"
    cmds = parse(
        {
            "sessionUpdate": "available_commands_update",
            "availableCommands": [{"name": "goal"}],
        }
    )
    assert cmds.commands == [{"name": "goal"}]
    opts = parse(
        {"sessionUpdate": "config_option_update", "configOptions": [{"id": "model"}]}
    )
    assert opts.config_options == [{"id": "model"}]
    mode = parse({"sessionUpdate": "current_mode_update", "currentModeId": "plan"})
    assert mode.mode_id == "plan"
    info = parse(
        {"sessionUpdate": "session_info_update", "title": "T", "_meta": {"k": 1}}
    )
    assert (info.title, info.meta) == ("T", {"k": 1})


def test_unknown_and_malformed():
    unknown = parse({"sessionUpdate": "brand_new_thing", "x": 1})
    assert isinstance(unknown, ev.UnknownUpdate)
    assert unknown.kind == "brand_new_thing"
    assert ev.parse_update({"sessionId": "s"}) is None
    assert ev.parse_update("nope") is None
    assert parse({"sessionUpdate": "plan", "entries": "bad"}).entries == []
    assert parse({"sessionUpdate": "usage_update", "used": "many"}).used is None
