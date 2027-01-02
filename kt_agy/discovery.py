"""What the signed-in agy reports in ``session/new`` (no prompt is sent).

One probe opens and closes a session in a KT-owned discovery home and reads
the model list (with each model's own thought levels), agy's current default
model and the account tier. Results are kept in process for a while, and one
``agy acp`` start answers every caller waiting for it.
"""

import asyncio
import copy
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kohakuterrarium.utils.config_dir import config_dir
from kohakuterrarium.utils.logging import get_logger

from kt_agy.acp.client import AcpClient
from kt_agy.acp.process import AgyLaunch, find_agy
from kt_agy.acp.session import AcpSession
from kt_agy.creature.defaults import load_defaults
from kt_agy.errors import AcpRpcError
from kt_agy.workspace.layout import AgyHome

logger = get_logger(__name__)

CACHE_SECONDS = 600.0
FETCH_TIMEOUT = 90.0


@dataclass(frozen=True)
class AgyModel:
    """One model agy offers, with the thought levels and modes it reported."""

    id: str
    name: str
    thought_levels: tuple[str, ...] = ()
    default_thought_level: str | None = None
    modes: tuple[str, ...] = ()


def discovery_home() -> AgyHome:
    """The KT-owned agy home used only for listing models."""
    return AgyHome(config_dir() / "kt-agy" / "discovery")


def _values(option: dict[str, Any] | None) -> tuple[str, ...]:
    return tuple(
        str(entry["value"])
        for entry in (option or {}).get("options") or []
        if isinstance(entry, dict) and "value" in entry
    )


def models_from_options(
    options: list[dict[str, Any]],
    thought_by_model: dict[str, dict[str, Any] | None] | None = None,
) -> list[AgyModel]:
    """The ``model`` select of ``configOptions``, with the thought levels and modes.

    ``thought_by_model`` maps a model id to its own ``thought_level`` select
    (``None``: the model offers none). A model it does not name gets the
    ``thought_level`` select of ``options``; the select's current value is the
    default level.
    """
    by_id = {str(o.get("id")): o for o in options if isinstance(o, dict)}
    shared = by_id.get("thought_level")
    modes = _values(by_id.get("mode"))
    models = []
    for entry in (by_id.get("model") or {}).get("options") or []:
        if isinstance(entry, dict) and entry.get("value"):
            value = str(entry["value"])
            name = str(entry.get("name") or value)
            thought = (thought_by_model or {}).get(value, shared)
            levels, default = _levels(thought)
            models.append(AgyModel(value, name, levels, default, modes))
    return models


def _levels(thought: dict[str, Any] | None) -> tuple[tuple[str, ...], str | None]:
    levels = _values(thought)
    current = (thought or {}).get("currentValue")
    default = str(current) if current is not None and str(current) in levels else None
    return levels, default


async def probe_thought_levels(session: AcpSession) -> dict[str, dict[str, Any] | None]:
    """Each model's ``thought_level`` select, read by switching ``session`` to it.

    agy reports the select of the session's current model only. A model agy
    refuses to switch to is left out.
    """
    found: dict[str, dict[str, Any] | None] = {}
    for model in _values(session.option("model")):
        try:
            await session.set_config_option("model", model)
        except AcpRpcError as exc:
            logger.warning(
                "agy refused a model during discovery", model=model, error=str(exc)
            )
            continue
        found[model] = copy.deepcopy(session.option("thought_level"))
    return found


def tier_name(meta: dict[str, Any]) -> str | None:
    """The account tier from a ``session/new`` ``_meta``."""
    tier = ((meta or {}).get("antigravity") or {}).get("tier")
    if isinstance(tier, dict):
        name = tier.get("name") or tier.get("id")
        return str(name) if name else None
    return None


@dataclass(frozen=True)
class AgyProbe:
    """One ``session/new`` answer: models, agy's default model, account tier."""

    models: tuple[AgyModel, ...]
    default_model: str | None = None
    tier: str | None = None


async def probe_agy(binary: str | None = None) -> AgyProbe:
    """Start ``agy acp``, open and close one session, return what it reported.

    ``binary`` is an ``agy_path`` (``None``: the usual lookup).

    Raises:
        AcpAuthRequired: agy is not signed in.
    """
    home = discovery_home()
    defaults = await asyncio.to_thread(load_defaults)
    await asyncio.to_thread(home.prepare)
    with tempfile.TemporaryDirectory(prefix="kt-agy-models-") as cwd:
        launch = AgyLaunch(
            binary=find_agy(binary),
            cwd=Path(cwd),
            disable_telemetry=bool(defaults.get("disable_telemetry")),
            **home.launch_options(),
        )
        client = AcpClient(launch, pid_dir=home.pid_dir)
        try:
            await client.start()
            session = await client.new_session(Path(cwd))
            model = session.option_value("model")
            options = copy.deepcopy(session.config_options)
            thought = await probe_thought_levels(session)
            probe = AgyProbe(
                models=tuple(models_from_options(options, thought)),
                default_model=str(model) if model else None,
                tier=tier_name(session.meta),
            )
            await session.close()
        finally:
            await client.close()
            await asyncio.to_thread(home.lead_to_login)
    return probe


async def fetch_models(binary: str | None = None) -> list[AgyModel]:
    """The model list of one :func:`probe_agy`."""
    return list((await probe_agy(binary)).models)


class ProbeCache:
    """``probe_agy`` results per binary, kept for ``CACHE_SECONDS``, one fetch at a time.

    Failures are not kept, so the next call tries again.
    """

    def __init__(self, fetch=probe_agy, ttl: float = CACHE_SECONDS):
        self._fetch = fetch
        self._ttl = ttl
        self._key: str | None = None
        self._value: AgyProbe | None = None
        self._stamp = 0.0
        self._task: asyncio.Task | None = None
        self._task_key: str | None = None

    def peek(self, binary: str | None = None) -> AgyProbe | None:
        """The kept probe of ``binary`` (even when expired), without fetching."""
        return self._value if self._key == binary else None

    async def get(self, binary: str | None = None, *, force: bool = False) -> AgyProbe:
        fresh = time.monotonic() - self._stamp < self._ttl
        if not force and self._value is not None and self._key == binary and fresh:
            return self._value
        running = self._task is not None and not self._task.done()
        if not running or self._task_key != binary:
            self._task = asyncio.ensure_future(
                asyncio.wait_for(self._fetch(binary), FETCH_TIMEOUT)
            )
            self._task_key = binary
        task = self._task
        try:
            value = await asyncio.shield(task)
        except Exception as exc:
            logger.warning("agy probe failed", error=str(exc)[:200])
            raise
        self._key, self._value, self._stamp = binary, value, time.monotonic()
        return value


PROBE_CACHE = ProbeCache()
