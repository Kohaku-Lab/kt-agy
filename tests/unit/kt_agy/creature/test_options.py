"""``kt_agy/creature/options.py``: extra_body keys of an agy creature."""

import pytest

from kt_agy.creature.options import (
    DEFAULT_APPROVAL_TIMEOUT,
    AgyOptionError,
    AgyOptions,
    option_choices,
    parse_options,
)


class TestParseOptions:
    def test_defaults(self):
        options = parse_options(None)
        assert options == AgyOptions()
        assert options.system_prompt_mode == "append" and not options.replace_prompt
        assert options.builtin_tools is None
        assert options.approval_timeout == DEFAULT_APPROVAL_TIMEOUT
        assert options.disable_telemetry is True
        assert options.skip_permissions is False

    def test_every_key(self):
        options = parse_options(
            {
                "agy_path": "/opt/agy",
                "system_prompt_mode": "replace",
                "builtin_tools": ["read_file", "run_command"],
                "thought_level": "low",
                "mode": "plan",
                "sandbox": True,
                "add_dirs": "~/docs",
                "approval_timeout": 0,
                "disable_telemetry": False,
                "skip_permissions": True,
                "temperature": 0.2,
            }
        )
        assert options.replace_prompt
        assert options.agy_path == "/opt/agy"
        assert options.builtin_tools == ("read_file", "run_command")
        assert (options.thought_level, options.mode) == ("low", "plan")
        assert options.sandbox and options.add_dirs == ("~/docs",)
        assert options.approval_timeout is None
        assert options.disable_telemetry is False
        assert options.skip_permissions is True

    def test_empty_allow_list_means_no_builtins(self):
        assert parse_options({"builtin_tools": []}).builtin_tools == ()

    @pytest.mark.parametrize(
        "body",
        [
            {"system_prompt_mode": "prepend"},
            {"mode": "yolo"},
            {"builtin_tools": ["read_file", "mcp_kt_glob"]},
            {"builtin_tools": [1]},
            {"add_dirs": {"a": 1}},
            {"approval_timeout": -1},
            {"approval_timeout": True},
            {"thought_level": 3},
            {"agy_path": ["x"]},
        ],
    )
    def test_invalid_values_raise(self, body):
        with pytest.raises(AgyOptionError):
            parse_options(body)


def test_option_choices():
    option = {"options": [{"value": "a"}, {"value": "b"}, {"name": "no value"}]}
    assert option_choices(option) == ["a", "b"]
    assert option_choices(None) == []
