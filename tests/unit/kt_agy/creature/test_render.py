"""``kt_agy/creature/render.py``: KT values to agy ACP values and back."""

import pytest

from kohakuterrarium.external.types import ExternalInput, ExternalToolResult
from kohakuterrarium.llm.message import ImagePart as KtImagePart

from kt_agy.creature.render import (
    OUTPUT_LIMIT,
    agent_error,
    call_args,
    call_error,
    call_name,
    call_output,
    input_text,
    is_kt_tool,
    plan_text,
    prompt_blocks,
    stop_reason,
    tool_result,
    turn_usage,
)
from kt_agy.mcp_bridge.host import ImagePart, TextPart

PNG = "data:image/png;base64,iVBORw0KGgo="


class TestInputs:
    @pytest.mark.parametrize(
        ("item", "text"),
        [
            (ExternalInput("hi"), "hi"),
            (
                ExternalInput(
                    "status?", "channel_message", channel="ops", sender="alice"
                ),
                "[Channel 'ops' from alice]: status?",
            ),
            (
                ExternalInput("x", "channel_message", source="bob"),
                "[Channel '?' from bob]: x",
            ),
            (
                ExternalInput("tick", "trigger", source="timer_1"),
                "[Trigger timer_1]: tick",
            ),
            (ExternalInput("tick", "trigger"), "[Trigger]: tick"),
            (
                ExternalInput("done", "tool_complete", source="job"),
                "[tool_complete from job]: done",
            ),
            (ExternalInput("done", "drive_x"), "[drive_x]: done"),
        ],
    )
    def test_input_text_prefixes_the_origin(self, item, text):
        assert input_text(item) == text

    def test_prompt_blocks_attach_data_images_and_note_others(self):
        inputs = [
            ExternalInput(
                "look",
                images=(
                    KtImagePart(url=PNG),
                    KtImagePart(url="https://example.com/a.png", source_name="a.png"),
                ),
            ),
            ExternalInput("again"),
        ]
        blocks = prompt_blocks(inputs, images=True)
        assert blocks[0] == {
            "type": "text",
            "text": "look\n[images not attached: a.png]",
        }
        assert blocks[1] == {
            "type": "image",
            "data": "iVBORw0KGgo=",
            "mimeType": "image/png",
        }
        assert blocks[2] == {"type": "text", "text": "again"}

    def test_prompt_blocks_without_image_support_send_text_only(self):
        blocks = prompt_blocks(
            [ExternalInput("x", images=(KtImagePart(url=PNG),))], False
        )
        assert blocks == [{"type": "text", "text": "x"}]

    def test_prompt_blocks_never_empty(self):
        assert prompt_blocks([], True) == [{"type": "text", "text": ""}]


class TestToolResult:
    def test_text_and_images(self):
        result = tool_result(
            ExternalToolResult(
                "out",
                images=(KtImagePart(url=PNG), KtImagePart(url="kt://img/1")),
                is_error=True,
            )
        )
        assert result.is_error
        assert result.parts == [
            TextPart("out"),
            ImagePart("iVBORw0KGgo=", "image/png"),
            TextPart("[image: kt://img/1]"),
        ]

    def test_empty_result_says_so(self):
        assert tool_result(ExternalToolResult("")).parts == [TextPart("(no output)")]


class TestToolCalls:
    def test_names_and_kt_tools(self):
        assert call_name({"name": "run_command", "title": "ls"}) == "run_command"
        assert call_name({"title": "ls"}) == "ls"
        assert call_name({}) == "tool"
        assert is_kt_tool("mcp_kt_glob") and not is_kt_tool("mcp_other_glob")

    def test_args_drop_tool_summary(self):
        raw = {"rawInput": {"CommandLine": "ls", "toolSummary": "list"}}
        assert call_args(raw) == {"CommandLine": "ls"}
        assert call_args({"args": {"Path": "a"}}) == {"Path": "a"}
        assert call_args({"title": "t"}) == {"title": "t"}

    def test_output_from_command_text_and_diffs(self):
        assert call_output({"rawOutput": {"output": "hi", "exit_code": 0}}) == "hi"
        assert call_output({"rawOutput": "lines"}) == "lines"
        text = {
            "content": [{"type": "content", "content": {"type": "text", "text": "t"}}]
        }
        assert call_output(text) == "t"
        edit = call_output(
            {
                "rawOutput": {},
                "content": [
                    {
                        "type": "diff",
                        "path": "/w/a.txt",
                        "oldText": "hello\n",
                        "newText": "bye\n",
                    }
                ],
            }
        )
        assert "--- a//w/a.txt" in edit and "-hello" in edit and "+bye" in edit
        new_file = call_output(
            {"content": [{"type": "diff", "path": "/w/b.txt", "newText": "x"}]}
        )
        assert "--- /dev/null" in new_file and "+x" in new_file
        assert call_output({"rawOutput": {"weird": 1}}) == '{"weird": 1}'
        assert call_output({}) == ""

    def test_output_is_truncated(self):
        text = call_output({"rawOutput": "x" * (OUTPUT_LIMIT + 10)})
        assert text.endswith("[truncated]") and len(text) < OUTPUT_LIMIT + 20

    def test_error_text(self):
        assert call_error({"rawOutput": {"error": "user denied permission"}}) == (
            "user denied permission"
        )
        assert call_error({"rawOutput": {"output": "boom"}}) == "boom"
        assert call_error({}) == "failed"


def test_plan_text():
    entries = [{"content": "look", "status": "completed"}, {"content": "fix"}]
    assert plan_text(entries) == "Plan:\n- [completed] look\n- [pending] fix\n"
    assert plan_text([]) == ""


def test_turn_usage_maps_agy_keys():
    usage = turn_usage(
        {
            "inputTokens": 40,
            "outputTokens": 2,
            "cachedReadTokens": 5,
            "cachedWriteTokens": 1,
            "thoughtTokens": 3,
            "totalTokens": 42,
            "extra": "x",
        },
        30,
        1000,
    )
    assert usage == {
        "prompt_tokens": 40,
        "completion_tokens": 2,
        "cached_tokens": 5,
        "cache_creation_input_tokens": 1,
        "reasoning_tokens": 3,
        "total_tokens": 42,
        "context_used": 30,
        "context_size": 1000,
    }
    assert turn_usage(None, None, None) == {}


class TestAgentError:
    def test_detected_only_for_a_bare_error_reply(self):
        text = "failed to construct executor: tool mcp_kt_x not found in registry"
        assert agent_error(f"  {text}\n", had_tool_calls=False) == text
        assert agent_error(text, had_tool_calls=True) is None
        assert agent_error("All good.", had_tool_calls=False) is None
        assert agent_error("", had_tool_calls=False) is None
        assert agent_error("not found in registry " * 200, had_tool_calls=False) is None


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("end_turn", "done"),
        ("cancelled", "interrupted"),
        ("max_tokens", "max_tokens"),
        ("refusal", "refusal"),
        ("", "done"),
        ("other", "other"),
    ],
)
def test_stop_reason(raw, reason):
    assert stop_reason(raw) == reason
