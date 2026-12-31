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
from kt_agy.errors import SIGN_IN_COMMAND, AcpAuthRequired, AgyError
from kt_agy.quota import QUOTA_CACHE, AgyQuota
from kt_agy.version import MIN_AGY_VERSION, format_version, read_version

LOGIN_COMMAND = SIGN_IN_COMMAND


def quota_fields(quota: AgyQuota, *, checked_at: float | None = None) -> dict[str, Any]:
    return {
        "available": True,
        "signed_in": True,
        **quota.to_dict(),
        "error": None,
        "checked_at": time.time() if checked_at is None else checked_at,
    }


def _empty_quota(
    *,
    signed_in: bool | None = None,
    error: str | None = None,
    checked_at: float | None = None,
) -> dict[str, Any]:
    return {
        "available": False,
        "signed_in": signed_in,
        "description": None,
        "remaining_credits": None,
        "groups": [],
        "error": error,
        "checked_at": time.time() if checked_at is None else checked_at,
    }


async def check_quota(
    agy_path: str | None, *, force: bool = False, cache=QUOTA_CACHE
) -> dict[str, Any]:
    """Locate agy, verify its version and read its account quota.

    Never raises for agy problems: they are reported in ``available``,
    ``signed_in`` and ``error``.
    """
    now = time.time()
    try:
        binary, _ = locate_agy(agy_path)
    except AgyError as exc:
        return _empty_quota(error=str(exc), checked_at=now)
    try:
        version = await read_version(binary)
    except AgyError as exc:
        return _empty_quota(error=str(exc), checked_at=now)
    if version < MIN_AGY_VERSION:
        min_ver = format_version(MIN_AGY_VERSION)
        return _empty_quota(
            error=f"agy {format_version(version)} is too old (needs >= {min_ver})",
            checked_at=now,
        )
    try:
        quota = await cache.get(agy_path, force=force)
    except AcpAuthRequired:
        return _empty_quota(signed_in=False, checked_at=time.time())
    except Exception as exc:
        return _empty_quota(
            error=str(exc) or type(exc).__name__, checked_at=time.time()
        )
    return quota_fields(quota)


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
    """Locate agy, read its version, probe the sign-in and read account quota.

    Never raises for agy problems: they are reported in ``error`` and the
    ``found`` / ``supported`` / ``signed_in`` fields (``None`` = not known).
    A quota failure (such as API-key sign-in without account quota) stays inside
    ``status["quota"]`` and never fails the sign-in check itself.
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
        "quota": None,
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
        status["quota"] = _empty_quota(signed_in=False)
        return status
    except Exception as exc:
        status["error"] = str(exc) or type(exc).__name__
        return status
    status.update(probe_fields(probe))
    if quota_cache is not None:
        try:
            quota = await quota_cache.get(agy_path, force=force)
        except AcpAuthRequired:
            status["quota"] = _empty_quota(signed_in=False)
        except Exception as exc:
            status["quota"] = _empty_quota(
                signed_in=True, error=str(exc) or type(exc).__name__
            )
        else:
            status["quota"] = quota_fields(quota)
    return status
