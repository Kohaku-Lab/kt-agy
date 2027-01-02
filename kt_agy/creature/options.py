"""``AgyCreature`` options, read from the selected profile's ``extra_body``.

A creature sets them in its config (``controller.extra_body``) or a preset
does (``thought_level`` / ``mode`` / ``sandbox`` are the preset's variation
groups, see ``kt_agy.variants``). A launch key it leaves out comes from the
package defaults (``kt_agy.creature.defaults``).
"""

from dataclasses import dataclass
from typing import Any

from kt_agy.errors import AgyError

PROMPT_MODES = ("append", "replace")
AGY_MODES = ("default", "accept-edits", "auto", "plan")
DEFAULT_APPROVAL_TIMEOUT = 600.0
DEFAULT_KEYS = (
    "agy_path",
    "system_prompt_mode",
    "approval_timeout",
    "disable_telemetry",
    "skip_permissions",
)


class AgyOptionError(AgyError, ValueError):
    """An ``extra_body`` option of an agy creature is invalid."""


@dataclass(frozen=True)
class AgyOptions:
    """Launch and session settings of one agy creature."""

    agy_path: str | None = None
    system_prompt_mode: str = "append"
    builtin_tools: tuple[str, ...] | None = None
    thought_level: str | None = None
    mode: str | None = None
    sandbox: bool = False
    add_dirs: tuple[str, ...] = ()
    approval_timeout: float | None = DEFAULT_APPROVAL_TIMEOUT
    disable_telemetry: bool = False
    skip_permissions: bool = False

    @property
    def replace_prompt(self) -> bool:
        return self.system_prompt_mode == "replace"


def _strings(value: Any, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
        return tuple(value)
    raise AgyOptionError(f"extra_body.{key} must be a list of strings")


def _timeout(value: Any) -> float | None:
    if value is None or value == 0:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    raise AgyOptionError("extra_body.approval_timeout must be a positive number or 0")


def _flag(body: dict[str, Any], key: str) -> bool:
    value = body.get(key, False)
    if not isinstance(value, bool):
        raise AgyOptionError(f"extra_body.{key} must be true or false")
    return value


def parse_options(
    extra_body: dict[str, Any] | None, defaults: dict[str, Any] | None = None
) -> AgyOptions:
    """Validate the agy keys of ``extra_body`` over ``defaults``; unknown keys are ignored.

    Only ``DEFAULT_KEYS`` are taken from ``defaults``.

    Raises:
        AgyOptionError: A known key has an invalid value.
    """
    body = dict(extra_body or {})
    base = {
        key: value
        for key, value in (defaults or {}).items()
        if key in DEFAULT_KEYS and key not in body
    }
    body = {**base, **body}
    prompt_mode = body.get("system_prompt_mode", "append")
    if prompt_mode not in PROMPT_MODES:
        raise AgyOptionError(
            f"extra_body.system_prompt_mode must be one of {PROMPT_MODES}, "
            f"not {prompt_mode!r}"
        )
    mode = body.get("mode")
    if mode is not None and mode not in AGY_MODES:
        raise AgyOptionError(f"extra_body.mode must be one of {AGY_MODES}")
    tools = body.get("builtin_tools")
    builtin_tools = None if tools is None else _strings(tools, "builtin_tools")
    if builtin_tools and any(name.startswith("mcp_") for name in builtin_tools):
        raise AgyOptionError(
            "extra_body.builtin_tools lists agy built-in tools only; KT tools "
            "are always offered through the bridge"
        )
    thought = body.get("thought_level")
    if thought is not None and not isinstance(thought, str):
        raise AgyOptionError("extra_body.thought_level must be a string")
    path = body.get("agy_path")
    if path is not None and not isinstance(path, str):
        raise AgyOptionError("extra_body.agy_path must be a string")
    return AgyOptions(
        agy_path=path,
        system_prompt_mode=prompt_mode,
        builtin_tools=builtin_tools,
        thought_level=thought,
        mode=mode,
        sandbox=bool(body.get("sandbox", False)),
        add_dirs=_strings(body.get("add_dirs"), "add_dirs"),
        approval_timeout=_timeout(
            body.get("approval_timeout", DEFAULT_APPROVAL_TIMEOUT)
        ),
        disable_telemetry=bool(body.get("disable_telemetry", False)),
        skip_permissions=_flag(body, "skip_permissions"),
    )


def option_choices(option: dict[str, Any] | None) -> list[str]:
    """The values a ``configOptions`` select offers."""
    values: list[str] = []
    for entry in (option or {}).get("options") or []:
        if isinstance(entry, dict) and "value" in entry:
            values.append(str(entry["value"]))
    return values
