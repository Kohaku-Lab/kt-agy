"""agy status and quota for the dashboard: binary, version, sign-in, tier, models, quota.

The sign-in check is the discovery probe (``session/new`` and
``session/close``, never a prompt), shared with model discovery through
``PROBE_CACHE``. Account quota comes from ``agy usage --json`` through
``QUOTA_CACHE``.
"""

import time
from typing import Any

from kt_agy.acp.process import locate_agy
from kt_agy.discovery import PROBE_CACHE, AgyProbe
from kt_agy.errors import (
    SIGN_IN_COMMAND,
    AcpAuthRequired,
    AgyError,
    sign_in_command,
)
from kt_agy.quota import QUOTA_CACHE
from kt_agy.version import MIN_AGY_VERSION, format_version, read_version


def empty_quota(
    *,
    signed_in: bool | None = None,
    error: str | None = None,
    login_command: str = SIGN_IN_COMMAND,
) -> dict[str, Any]:
    """The quota of an account of which nothing is known."""
    return {
        "available": False,
        "signed_in": signed_in,
        "description": None,
        "remaining_credits": None,
        "groups": [],
        "error": error,
        "login_command": login_command,
    }


async def check_quota(
    agy_path: str | None, *, force: bool = False, cache=QUOTA_CACHE
) -> dict[str, Any]:
    """The account quota that agy tells, or what it told less than a minute ago.

    Never raises for agy problems: they are reported in ``available``,
    ``signed_in`` and ``error``.
    """
    try:
        quota = await cache.get(agy_path, force=force)
    except AcpAuthRequired as exc:
        return empty_quota(signed_in=False, login_command=exc.command)
    except Exception as exc:
        return empty_quota(error=str(exc) or type(exc).__name__)
    return {
        "available": True,
        "signed_in": True,
        **quota.to_dict(),
        "error": None,
    }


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
    agy_path: str | None,
    *,
    force: bool = False,
    cache=PROBE_CACHE,
    quota_cache=QUOTA_CACHE,
) -> dict[str, Any]:
    """Locate agy, read its version and probe the sign-in.

    A forced check forgets the kept quota: agy may be another one, or signed out.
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
        "login_command": SIGN_IN_COMMAND,
        "checked_at": time.time(),
    }
    if force:
        quota_cache.forget()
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
    status["login_command"] = sign_in_command(version)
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
