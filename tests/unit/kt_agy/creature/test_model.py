"""``kt_agy/creature/model.py``: model, thought level and mode on the agy session."""

import asyncio

import pytest

from kt_agy.creature.defaults import save_defaults
from kt_agy.creature.options import AgyOptionError

from agy_helpers import argv_lines, build_agy, plain_model, sent, until


def applied(agy) -> list[tuple[str, str]]:
    return [(p["configId"], p["value"]) for p in sent(agy, "session/set_config_option")]


async def test_lowered_thought_level_is_read_back(agy, tmp_path):
    creature, _ = build_agy(tmp_path, extra_body={"thought_level": "xhigh"})
    async with creature:
        await creature.run("echo hi")
        assert ("thought_level", "xhigh") in applied(agy)
        assert creature.harness_state()["thought_level"] == "high"


async def test_reasoning_effort_is_a_soft_fallback(agy, tmp_path):
    plain = plain_model()
    creature, _ = build_agy(tmp_path, llm_profile=plain, reasoning_effort="low")
    async with creature:
        await creature.run("echo hi")
        assert ("thought_level", "low") in applied(agy)
    unknown, _ = build_agy(tmp_path, llm_profile=plain, reasoning_effort="minimal")
    assert unknown.llm_profile.reasoning_effort == "minimal"
    async with unknown:
        result = await unknown.run("echo hi")
        assert result.status == "ok"
        assert ("thought_level", "minimal") not in applied(agy)
        assert unknown.harness_state()["thought_level"] == "high"


async def test_an_explicit_value_agy_does_not_offer_fails_the_turn(agy, tmp_path):
    creature, out = build_agy(tmp_path, extra_body={"thought_level": "medium"})
    async with creature:
        result = await creature.run("echo hi", raise_on_error=False)
        assert result.status == "error"
        assert "no thought_level 'medium'" in result.error
        assert sent(agy, "session/prompt") == []
        assert ("model", "gemini-4-hydrogen") not in applied(agy)


async def test_switch_model_within_agy(agy, tmp_path):
    creature, _ = build_agy(tmp_path)
    async with creature:
        await creature.run("echo one")
        assert creature.switch_model("agy/gemini-4-neon") == "agy/gemini-4-neon"
        await creature.run("echo two")
        assert applied(agy)[-1] == ("model", "gemini-4-neon")
        assert creature.harness_state()["model"] == "gemini-4-neon"
        assert len(sent(agy, "session/new")) == 1


async def test_set_model_rejects_an_unknown_model_and_keeps_options(agy, tmp_path):
    creature, _ = build_agy(tmp_path, extra_body={"thought_level": "low"})
    async with creature:
        await creature.set_model("gemini-4-hydrogen", {"extra_body": {"mode": "plan"}})
        assert sent(agy, "session/set_config_option") == []
        await creature.run("echo hi")
        assert ("mode", "plan") in applied(agy)
        before = creature._agy_options
        with pytest.raises(AgyOptionError, match="no model 'gemini-9'"):
            await creature.set_model("gemini-9", {"extra_body": {"mode": "auto"}})
        assert creature._agy_options is before
        with pytest.raises(AgyOptionError, match="no thought_level"):
            await creature.set_model(
                "gemini-4-hydrogen", {"extra_body": {"thought_level": "medium"}}
            )
        assert creature._agy_options is before
        await creature.set_model(
            "gemini-4-hydrogen", {"extra_body": {"mode": "default"}}
        )
        assert creature._agy_options.mode == "default"
        assert applied(agy)[-1] == ("mode", "default")


async def test_new_launch_options_restart_agy_on_the_next_turn(agy, tmp_path):
    creature, _ = build_agy(tmp_path)
    async with creature:
        await creature.run("echo one")
        assert "--sandbox" not in argv_lines(agy)[-1]
        await creature.set_model("gemini-4-hydrogen", {"extra_body": {"sandbox": True}})
        await creature.run("echo two")
        assert len(argv_lines(agy)) == 2
        assert "--sandbox" in argv_lines(agy)[-1]
        assert sent(agy, "session/resume")[-1]["sessionId"] == "s-1"


async def test_the_preset_default_variants_apply_at_start(agy, tmp_path):
    creature, _ = build_agy(tmp_path)
    async with creature:
        assert "--sandbox" not in argv_lines(agy)[0]
        await creature.run("echo hi")
        assert applied(agy) == [("model", "gemini-4-hydrogen")]
        assert creature._agy_options.thought_level == "high"
        assert creature._agy_options.mode == "default"
        state = creature.harness_state()
        assert (state["thought_level"], state["mode"]) == ("high", "default")
    picked, _ = build_agy(
        tmp_path, llm_profile="agy/gemini-4-hydrogen@thought_level=low,sandbox=on"
    )
    async with picked:
        assert "--sandbox" in argv_lines(agy)[-1]
        await picked.run("echo hi")
        assert ("thought_level", "low") in applied(agy)


async def test_a_variant_switch_applies_thought_level_and_mode_live(agy, tmp_path):
    creature, _ = build_agy(tmp_path)
    async with creature:
        await creature.run("echo one")
        selector = "agy/gemini-4-hydrogen@mode=plan,thought_level=low"
        assert creature.switch_model(selector) == selector
        await creature.run("echo two")
        assert applied(agy)[-2:] == [("thought_level", "low"), ("mode", "plan")]
        state = creature.harness_state()
        assert (state["thought_level"], state["mode"]) == ("low", "plan")
        assert len(argv_lines(agy)) == 1 and len(sent(agy, "session/new")) == 1
        assert not creature.agy_restart_pending()


async def test_changing_skip_permissions_restarts_agy_at_the_next_turn(agy, tmp_path):
    flag = "--dangerously-skip-permissions"
    creature, _ = build_agy(tmp_path)
    async with creature:
        await creature.run("echo one")
        assert flag not in argv_lines(agy)[0]
        await creature.set_model(
            "gemini-4-hydrogen", {"extra_body": {"skip_permissions": True}}
        )
        assert creature.agy_restart_pending()
        await creature.run("echo two")
        assert flag in argv_lines(agy)[-1]
        assert sent(agy, "session/resume")[-1]["sessionId"] == "s-1"
        assert not creature.agy_restart_pending()


async def test_a_sandbox_variant_restarts_agy_at_the_next_turn_only(agy, tmp_path):
    creature, _ = build_agy(tmp_path)
    async with creature:
        await creature.run("echo one")
        turn = asyncio.create_task(creature.run("slow 1"))
        await until(lambda: len(sent(agy, "session/prompt")) == 2)
        creature.switch_model("agy/gemini-4-hydrogen@sandbox=on")
        result = await turn
        assert "slow done" in result.text
        assert len(argv_lines(agy)) == 1
        await creature.set_model(
            "gemini-4-hydrogen",
            {"extra_body": {"thought_level": "low", "sandbox": True}},
        )
        assert creature.agy_restart_pending()
        assert len(argv_lines(agy)) == 1
        assert applied(agy)[-1] == ("thought_level", "low")
        await creature.run("echo two")
        assert len(argv_lines(agy)) == 2
        assert "--sandbox" in argv_lines(agy)[-1]
        assert sent(agy, "session/resume")[-1]["sessionId"] == "s-1"
        assert not creature.agy_restart_pending()


async def test_a_variant_switch_keeps_the_creature_launch_options(agy, tmp_path):
    save_defaults({"disable_telemetry": False})
    creature, _ = build_agy(tmp_path, extra_body={"system_prompt_mode": "replace"})
    async with creature:
        await creature.run("echo one")
        assert "--agent" in argv_lines(agy)[0]
        creature.switch_model("agy/gemini-4-neon@thought_level=low")
        await creature.run("echo two")
        assert applied(agy)[-2:] == [
            ("model", "gemini-4-neon"),
            ("thought_level", "low"),
        ]
        assert creature._agy_options.replace_prompt
        assert not creature._agy_options.disable_telemetry
        assert len(argv_lines(agy)) == 1
