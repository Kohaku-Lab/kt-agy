"""``kt_agy/variants.py`` and the agy entries of ``kohaku.yaml``."""

from pathlib import Path

import pytest
import yaml

from kohakuterrarium.llm.discovery.discovery import DiscoveredModel
from kohakuterrarium.llm.presets.drafts import catalog_rows
from kohakuterrarium.llm.profiles.resolve import resolve_controller_llm
from kohakuterrarium.llm.profiles.variations import (
    apply_variation_groups,
    check_variation_groups,
)

from kt_agy.creature.options import AGY_MODES, parse_options
from kt_agy.variants import THOUGHT_LEVELS, agy_variants

MANIFEST = Path(__file__).resolve().parents[3] / "kohaku.yaml"


def manifest() -> dict:
    return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))


class TestAgyVariants:
    def test_shape_and_defaults(self):
        fields = agy_variants(("low", "high"), "low", ("default", "plan"))
        assert fields == {
            "extra_body": {"thought_level": "low", "mode": "default", "sandbox": False},
            "variation_groups": {
                "thought_level": {
                    "low": {"extra_body.thought_level": "low"},
                    "high": {"extra_body.thought_level": "high"},
                },
                "mode": {
                    "default": {"extra_body.mode": "default"},
                    "plan": {"extra_body.mode": "plan"},
                },
                "sandbox": {
                    "off": {"extra_body.sandbox": False},
                    "on": {"extra_body.sandbox": True},
                },
            },
        }
        check_variation_groups(fields["variation_groups"])

    @pytest.mark.parametrize(
        ("levels", "default", "expected"),
        [
            (("low", "high", "xhigh"), "xhigh", "xhigh"),
            (("low", "high"), "max", "high"),
            (("low", "high"), None, "high"),
            (("minimal", "low"), None, "minimal"),
        ],
    )
    def test_default_thought_level(self, levels, default, expected):
        assert agy_variants(levels, default)["extra_body"]["thought_level"] == expected

    def test_unknown_modes_and_no_levels(self):
        fields = agy_variants((), None, ("plan", "turbo"))
        assert "thought_level" not in fields["variation_groups"]
        assert "thought_level" not in fields["extra_body"]
        assert list(fields["variation_groups"]["mode"]) == ["plan"]
        assert fields["extra_body"]["mode"] == "plan"
        assert list(agy_variants((), None, ("turbo",))["variation_groups"]["mode"]) == (
            list(AGY_MODES)
        )

    def test_every_selection_gives_options_agy_creature_accepts(self):
        fields = agy_variants()
        groups = fields["variation_groups"]
        picked = apply_variation_groups(
            {"extra_body": fields["extra_body"]},
            groups,
            {"thought_level": "xhigh", "mode": "accept-edits", "sandbox": "on"},
        )
        options = parse_options(picked["extra_body"])
        assert (options.thought_level, options.mode, options.sandbox) == (
            "xhigh",
            "accept-edits",
            True,
        )
        for mode in groups["mode"]:
            parse_options(
                apply_variation_groups({}, groups, {"mode": mode})["extra_body"]
            )


class TestManifest:
    def test_backend_declares_the_selection_flags(self):
        [entry] = manifest()["llm_backends"]
        assert entry["exclusive_models"] is True
        assert entry["locked_creature"] is True
        assert entry["creature_class"] == "kt_agy.creature:AgyCreature"

    def test_every_shipped_preset_carries_the_three_groups(self):
        presets = manifest()["llm_presets"]
        assert len(presets) == 4
        levels = {
            "gemini-helium": THOUGHT_LEVELS,
            "gemini-4-neon": THOUGHT_LEVELS,
            "gemini-4-carbon": ("low", "medium", "high"),
            "gemini-4-hydrogen": THOUGHT_LEVELS,
        }
        assert [p["name"] for p in presets] == list(levels)
        for preset in presets:
            expected = agy_variants(levels[preset["name"]])
            assert preset["provider"] == "agy"
            assert set(preset["variation_groups"]) == {
                "thought_level",
                "mode",
                "sandbox",
            }
            assert preset["variation_groups"] == expected["variation_groups"]
            assert preset["extra_body"] == expected["extra_body"]
            check_variation_groups(preset["variation_groups"])

    def test_shipped_creature_uses_gemini_helium(self, kt_agy_installed):
        creature_config = yaml.safe_load(
            (MANIFEST.parent / "creatures" / "agy" / "config.yaml").read_text(
                encoding="utf-8"
            )
        )
        llm = creature_config["controller"]["llm"]
        assert llm == "agy/gemini-helium"
        resolved = resolve_controller_llm({}, llm=llm)
        assert resolved.model == "gemini-helium"

    @pytest.mark.parametrize(
        "name",
        ["gemini-helium", "gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen"],
    )
    def test_kt_resolves_a_variant_selector(self, kt_agy_installed, name):
        base = resolve_controller_llm({}, llm=f"agy/{name}")
        assert base.extra_body == {
            "thought_level": "high",
            "mode": "default",
            "sandbox": False,
        }
        picked = resolve_controller_llm(
            {}, llm=f"agy/{name}@thought_level=low,mode=plan,sandbox=on"
        )
        assert picked.model == name
        assert picked.extra_body == {
            "thought_level": "low",
            "mode": "plan",
            "sandbox": True,
        }
        again = resolve_controller_llm({}, llm=f"agy/{name}")
        assert again.extra_body["thought_level"] == "high"


def test_discovery_rows_suggest_the_groups(kt_agy_installed):
    """KT keeps the package-suggested groups in the discovery draft."""
    model = DiscoveredModel(
        id="gemini-9-test",
        name="Gemini 9",
        reasoning_levels=("low", "high"),
        preset=agy_variants(("low", "high"), "low", ("default", "auto")),
    )
    [row] = catalog_rows("agy", [model])
    draft = row["preset"]
    assert draft["extra_body"] == {
        "thought_level": "low",
        "mode": "default",
        "sandbox": False,
    }
    assert draft["variation_groups"]["thought_level"] == {
        "low": {"extra_body.thought_level": "low"},
        "high": {"extra_body.thought_level": "high"},
    }
    assert list(draft["variation_groups"]["mode"]) == ["default", "auto"]
    assert list(draft["variation_groups"]["sandbox"]) == ["off", "on"]
