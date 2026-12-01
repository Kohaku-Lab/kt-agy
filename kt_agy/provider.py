"""The ``agy`` entry of ``llm_backends:``: model discovery and doctor only.

agy runs its own agent loop, so it is never a KT model step: building a
provider from a profile raises. agy is meant to run as an external creature.
"""

import asyncio
import shutil
import subprocess
from typing import Any

from kohakuterrarium.errors import LLMNotConfiguredError
from kohakuterrarium.llm.discovery import DiscoveredModel

from kt_agy.acp.process import find_agy
from kt_agy.creature.defaults import load_defaults
from kt_agy.discovery import PROBE_CACHE
from kt_agy.errors import AgyProcessError
from kt_agy.variants import agy_variants
from kt_agy.version import format_version, parse_version, require_supported

NOT_A_MODEL_STEP = (
    "agy runs its own agent loop and cannot be a KohakuTerrarium model step. "
    "Run it as an external creature instead."
)


class AgyBackend:
    """Package backend class for agy: lists models, never builds a provider."""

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
    def doctor(cls) -> str:
        """One-line agy status for ``kt doctor``; raises when unusable."""
        binary = find_agy(load_defaults().get("agy_path"))
        try:
            out = subprocess.run(
                [binary, "--version"],
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise AgyProcessError(f"{binary} --version failed: {exc}") from exc
        version = parse_version(out.stdout)
        require_supported(version)
        where = shutil.which("agy") or binary
        return f"agy {format_version(version)} at {where}"
