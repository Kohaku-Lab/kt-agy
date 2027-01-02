"""``kt_agy/creature/defaults.py``: package defaults, and how a creature uses them."""

import json

import pytest

from kt_agy.creature.defaults import (
    clean_defaults,
    defaults_file,
    load_defaults,
    save_defaults,
)
from kt_agy.creature.options import AgyOptionError, parse_options

from agy_helpers import argv_lines, build_agy, sent


def applied(agy) -> list[tuple[str, str]]:
    return [(p["configId"], p["value"]) for p in sent(agy, "session/set_config_option")]


class TestStore:
    def test_round_trip_drops_unset_and_unknown_keys(self, isolated_config):
        assert load_defaults() == {}
        saved = save_defaults(
            {
                "system_prompt_mode": " replace ",
                "agy_path": "",
                "approval_timeout": 0,
                "disable_telemetry": None,
                "add_dirs": ["/x"],
            }
        )
        assert saved == {"system_prompt_mode": "replace", "approval_timeout": 0}
        assert defaults_file() == isolated_config / "kt-agy" / "defaults.json"
        assert json.loads(defaults_file().read_text()) == saved
        assert load_defaults() == saved

    def test_variant_keys_are_not_defaults(self, isolated_config):
        saved = save_defaults({"thought_level": "low", "mode": "plan", "sandbox": True})
        assert saved == {}
        assert load_defaults() == {}

    def test_an_older_file_with_variant_keys_still_loads(self, isolated_config):
        defaults_file().parent.mkdir(parents=True, exist_ok=True)
        defaults_file().write_text(
            json.dumps(
                {
                    "thought_level": 3,
                    "mode": "yolo",
                    "sandbox": "yes",
                    "approval_timeout": 30,
                }
            )
        )
        assert load_defaults() == {"approval_timeout": 30}

    @pytest.mark.parametrize(
        "values",
        [
            {"system_prompt_mode": "prepend"},
            {"approval_timeout": -5},
            {"disable_telemetry": 1},
            {"skip_permissions": "yes"},
            {"agy_path": ["x"]},
        ],
    )
    def test_invalid_values_are_refused_and_nothing_is_written(
        self, isolated_config, values
    ):
        save_defaults({"approval_timeout": 30})
        with pytest.raises(AgyOptionError):
            save_defaults(values)
        assert load_defaults() == {"approval_timeout": 30}

    def test_a_broken_file_is_ignored(self, isolated_config):
        defaults_file().parent.mkdir(parents=True, exist_ok=True)
        defaults_file().write_text("{not json")
        assert load_defaults() == {}
        defaults_file().write_text(json.dumps({"system_prompt_mode": "prepend"}))
        assert load_defaults() == {}
        with pytest.raises(AgyOptionError):
            clean_defaults(["mode"])


class TestParseOptions:
    def test_extra_body_wins_over_defaults(self):
        options = parse_options(
            {"system_prompt_mode": "append", "mode": "auto"},
            {"system_prompt_mode": "replace", "approval_timeout": 30},
        )
        assert not options.replace_prompt and options.mode == "auto"
        assert options.approval_timeout == 30.0

    def test_variant_and_unknown_default_keys_are_ignored(self):
        defaults = {
            "thought_level": "low",
            "mode": "plan",
            "sandbox": True,
            "add_dirs": ["/x"],
            "builtin_tools": [],
        }
        assert parse_options({}, defaults) == parse_options({})


def _dir(parent, name):
    folder = parent / name
    folder.mkdir()
    return folder


class TestCreatureUsesDefaults:
    async def test_defaults_apply_when_extra_body_is_silent(self, agy, tmp_path):
        save_defaults({"system_prompt_mode": "replace", "disable_telemetry": True})
        creature, _ = build_agy(tmp_path)
        async with creature:
            [argv] = argv_lines(agy)
            assert "--disable-telemetry" in argv
            assert "--agent" in argv
            assert creature._agy_options.replace_prompt

    async def test_skip_permissions_is_off_until_a_default_or_creature_sets_it(
        self, agy, tmp_path
    ):
        flag = "--dangerously-skip-permissions"
        creature, _ = build_agy(tmp_path)
        async with creature:
            assert flag not in argv_lines(agy)[0]
        save_defaults({"skip_permissions": True})
        creature, _ = build_agy(_dir(tmp_path, "b"))
        async with creature:
            assert flag in argv_lines(agy)[-1]
        creature, _ = build_agy(
            _dir(tmp_path, "c"), extra_body={"skip_permissions": False}
        )
        async with creature:
            assert flag not in argv_lines(agy)[-1]

    @pytest.mark.parametrize("off", [True, False])
    async def test_extra_body_wins(self, agy, tmp_path, off):
        save_defaults({"disable_telemetry": not off})
        creature, _ = build_agy(tmp_path, extra_body={"disable_telemetry": off})
        async with creature:
            assert ("--disable-telemetry" in argv_lines(agy)[0]) is off

    async def test_a_default_agy_path_is_used_and_must_exist(self, agy, tmp_path):
        save_defaults({"agy_path": str(tmp_path / "missing" / "agy")})
        creature, out = build_agy(tmp_path)
        async with creature:
            result = await creature.run("echo hi", raise_on_error=False)
            assert result.status == "error"
            assert "agy_path" in result.error
        assert argv_lines(agy) == []
