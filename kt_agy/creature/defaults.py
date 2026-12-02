"""Package-wide default options for agy creatures (Settings → Antigravity).

Stored as ``<KT config dir>/kt-agy/defaults.json``. Keys are the
``DEFAULT_KEYS`` of ``kt_agy.creature.options``; any other key in the file
(such as ``thought_level`` / ``mode`` / ``sandbox`` of older versions, now
model variants) is ignored. A creature's own ``controller.extra_body`` wins
over every key here. Every function is blocking (small file I/O) and can be
to_thread.
"""

import json
import os
from pathlib import Path
from typing import Any

from kohakuterrarium.utils.config_dir import config_dir
from kohakuterrarium.utils.logging import get_logger

from kt_agy.creature.options import DEFAULT_KEYS, AgyOptionError, parse_options

logger = get_logger(__name__)


def defaults_file() -> Path:
    return config_dir() / "kt-agy" / "defaults.json"


def clean_defaults(values: dict[str, Any]) -> dict[str, Any]:
    """Known keys with a set value, validated as agy options.

    ``None`` and empty strings mean "not set" and are dropped.

    Raises:
        AgyOptionError: A value is invalid.
    """
    if not isinstance(values, dict):
        raise AgyOptionError("defaults must be an object")
    clean: dict[str, Any] = {}
    for key in DEFAULT_KEYS:
        value = values.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        clean[key] = value.strip() if isinstance(value, str) else value
    for key in ("disable_telemetry", "skip_permissions"):
        if key in clean and not isinstance(clean[key], bool):
            raise AgyOptionError(f"default {key} must be true or false")
    parse_options({}, clean)
    return clean


def load_defaults() -> dict[str, Any]:
    """The saved defaults; ``{}`` when none are saved or the file is invalid."""
    path = defaults_file()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("Cannot read kt-agy defaults", path=str(path), error=str(exc))
        return {}
    try:
        return clean_defaults(raw)
    except AgyOptionError as exc:
        logger.warning(
            "Ignoring invalid kt-agy defaults", path=str(path), error=str(exc)
        )
        return {}


def save_defaults(values: dict[str, Any]) -> dict[str, Any]:
    """Validate and store ``values``; returns what was stored.

    Raises:
        AgyOptionError: A value is invalid; nothing is written.
    """
    clean = clean_defaults(values)
    path = defaults_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return clean
