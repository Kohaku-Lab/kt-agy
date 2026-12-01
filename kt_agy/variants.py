"""Variation groups of agy presets: thought level, mode and sandbox.

Each group patches the ``extra_body`` key ``AgyCreature`` reads, so the
options show as variant chips in KT's model picker. The preset's base
``extra_body`` holds the default of every group.
"""

from typing import Any

from kt_agy.creature.options import AGY_MODES

THOUGHT_LEVELS = ("low", "medium", "high", "xhigh")
DEFAULT_THOUGHT_LEVEL = "high"
DEFAULT_MODE = "default"
SANDBOX_OPTIONS = {"off": False, "on": True}


def _default(choices: tuple[str, ...], *preferred: str | None) -> str:
    for value in preferred:
        if value and value in choices:
            return value
    return choices[0]


def agy_variants(
    thought_levels: tuple[str, ...] | list[str] = THOUGHT_LEVELS,
    default_thought_level: str | None = None,
    modes: tuple[str, ...] | list[str] = AGY_MODES,
) -> dict[str, Any]:
    """Preset fields (``extra_body`` + ``variation_groups``) for one agy model.

    ``thought_levels`` and ``modes`` are what agy offers; a mode agy reports
    that ``AgyCreature`` does not know is left out. Without thought levels
    there is no thought level group.
    """
    levels = tuple(dict.fromkeys(str(level) for level in thought_levels if level))
    known = tuple(m for m in dict.fromkeys(modes) if m in AGY_MODES) or AGY_MODES
    extra_body: dict[str, Any] = {}
    groups: dict[str, dict[str, dict[str, Any]]] = {}
    if levels:
        extra_body["thought_level"] = _default(
            levels, default_thought_level, DEFAULT_THOUGHT_LEVEL
        )
        groups["thought_level"] = {
            level: {"extra_body.thought_level": level} for level in levels
        }
    extra_body["mode"] = _default(known, DEFAULT_MODE)
    groups["mode"] = {mode: {"extra_body.mode": mode} for mode in known}
    extra_body["sandbox"] = False
    groups["sandbox"] = {
        name: {"extra_body.sandbox": value} for name, value in SANDBOX_OPTIONS.items()
    }
    return {"extra_body": extra_body, "variation_groups": groups}
