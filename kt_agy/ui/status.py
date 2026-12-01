"""agy status for the Settings section: binary, version, sign-in, tier, models.

The sign-in check is the discovery probe (``session/new`` and
``session/close``, never a prompt), shared with model discovery through
``PROBE_CACHE``.
"""

import time
from typing import Any

from kt_agy.acp.process import locate_agy
from kt_agy.discovery import PROBE_CACHE, AgyProbe
from kt_agy.errors import AcpAuthRequired, AgyError
from kt_agy.version import MIN_AGY_VERSION, format_version, read_version

LOGIN_COMMAND = "agy acp --login"


def probe_fields(probe: AgyProbe) -> dict[str, Any]:
    levels: list[str] = []
    for model in probe.models:
        levels += [level for level in model.thought_levels if level not in levels]
    return {
        "signed_in": True,
        "tier": probe.tier,
        "default_model": probe.default_model,
        "models": [
            {"id": m.id, "name": m.name, "thought_levels": list(m.thought_levels)}
            for m in probe.models
        ],
        "thought_levels": levels,
    }


async def check_status(
    agy_path: str | None, *, force: bool = False, cache=PROBE_CACHE
) -> dict[str, Any]:
    """Locate agy, read its version and probe the sign-in.

    Never raises for agy problems: they are reported in ``error`` and the
    ``found`` / ``supported`` / ``signed_in`` fields (``None`` = not known).
    """
    status: dict[str, Any] = {
        "found": False,
        "binary": None,
        "source": None,
        "agy_path": agy_path,
        "version": None,
        "min_version": format_version(MIN_AGY_VERSION),
        "supported": None,
        "signed_in": None,
        "tier": None,
        "default_model": None,
        "models": [],
        "thought_levels": [],
        "error": None,
        "login_command": LOGIN_COMMAND,
        "checked_at": time.time(),
    }
    try:
        binary, source = locate_agy(agy_path)
    except AgyError as exc:
        status["error"] = str(exc)
        return status
    status.update(found=True, binary=binary, source=source)
    try:
        version = await read_version(binary)
    except AgyError as exc:
        status["error"] = str(exc)
        return status
    status["version"] = format_version(version)
    status["supported"] = version >= MIN_AGY_VERSION
    if not status["supported"]:
        return status
    try:
        probe = await cache.get(agy_path, force=force)
    except AcpAuthRequired:
        status["signed_in"] = False
        return status
    except Exception as exc:
        status["error"] = str(exc) or type(exc).__name__
        return status
    status.update(probe_fields(probe))
    return status
