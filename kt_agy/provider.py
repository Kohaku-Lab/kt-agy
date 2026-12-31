"""The ``agy`` entry of ``llm_backends:``: model discovery, plan windows and doctor.

agy runs its own agent loop, so it is never a KT model step: building a
provider from a profile raises. agy is meant to run as an external creature.
"""

import asyncio
import shutil
import subprocess
from datetime import datetime
from typing import Any

from kohakuterrarium.errors import LLMNotConfiguredError

from kt_agy.acp.process import find_agy
from kt_agy.creature.defaults import load_defaults
from kt_agy.discovery import PROBE_CACHE
from kt_agy.errors import AcpAuthRequired, AgyNoQuotaError, AgyProcessError
from kt_agy.kt.models import DiscoveredModel
from kt_agy.quota import QUOTA_CACHE
from kt_agy.variants import agy_variants
from kt_agy.version import format_version, parse_version, require_supported

NOT_A_MODEL_STEP = (
    "agy runs its own agent loop and cannot be a KohakuTerrarium model step. "
    "Run it as an external creature instead."
)
MINUTES = {"5h": 300, "weekly": 7 * 24 * 60}


def _resets_at(reset_time: str | None) -> float | None:
    if not reset_time:
        return None
    try:
        return datetime.fromisoformat(reset_time.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class AgyBackend:
    """Package backend class for agy: lists models and quota, never builds a provider."""

    @classmethod
    def from_profile(cls, profile: Any) -> Any:
        raise LLMNotConfiguredError(NOT_A_MODEL_STEP)

    @classmethod
    async def discover_models(cls, backend: Any) -> list[DiscoveredModel]:
        """The models the signed-in agy offers, read from ``session/new``.

        Each suggests a preset whose variation groups are the thought levels
        and modes agy reported, plus sandbox off / on.
        """
        defaults = await asyncio.to_thread(load_defaults)
        probe = await PROBE_CACHE.get(defaults.get("agy_path"))
        return [
            DiscoveredModel(
                id=model.id,
                name=model.name,
                input_modalities=("text", "image"),
                output_modalities=("text",),
                reasoning_levels=model.thought_levels,
                preset=agy_variants(
                    model.thought_levels, model.default_thought_level, model.modes
                ),
            )
            for model in probe.models
        ]

    @classmethod
    async def plan_windows(cls, backend: Any) -> list[dict[str, Any]]:
        """Quota windows for the Providers and usage views of KohakuTerrarium 3.0.3+.

        Empty for an account that is signed out or has no quota.
        """
        defaults = await asyncio.to_thread(load_defaults)
        try:
            quota = await QUOTA_CACHE.get(defaults.get("agy_path"))
        except (AcpAuthRequired, AgyNoQuotaError):
            return []
        return [
            {
                "name": group.name,
                "minutes": MINUTES.get(bucket.window or ""),
                "used_percent": round(100 * (1 - bucket.remaining_fraction)),
                "resets_at": _resets_at(bucket.reset_time),
            }
            for group in quota.groups
            for bucket in group.buckets
            if not bucket.disabled and bucket.remaining_fraction is not None
        ]

    @classmethod
    def doctor(cls) -> str:
        """One-line agy status for ``kt doctor``; raises when unusable."""
        binary = find_agy(load_defaults().get("agy_path"))
        try:
            out = subprocess.run(
                [binary, "--version"],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise AgyProcessError(f"{binary} --version failed: {exc}") from exc
        version = parse_version(out.stdout)
        require_supported(version)
        where = shutil.which("agy") or binary
        return f"agy {format_version(version)} at {where}"
