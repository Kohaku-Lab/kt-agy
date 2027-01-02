"""Account quota usage reported by ``agy usage --json``.

Runs the signed-in ``agy`` CLI in a temporary folder without sending a model
prompt or touching credentials. When an older ``agy`` (1.5.x) predates the
``usage`` subcommand, falls back to ``agy -p "/usage" --output-format json``.
Results are kept in process briefly so concurrent views share one CLI call.
"""

import asyncio
import json
import math
import re
import tempfile
import time
from dataclasses import dataclass
from typing import Any

from kohakuterrarium.utils.logging import get_logger

from kt_agy.acp.process import find_agy
from kt_agy.errors import (
    AcpAuthRequired,
    AgyError,
    AgyNoQuotaError,
    AgyProcessError,
    sign_in_command,
)
from kt_agy.kt.programs import end_program, start_program
from kt_agy.version import check_agy_version

logger = get_logger(__name__)

CACHE_SECONDS = 60.0
QUOTA_TIMEOUT = 30.0

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_COUNT_RE = re.compile(r"^(-?\d+(?:\.\d+)?)\s+remaining$", re.IGNORECASE)
_PCT_RE = re.compile(r"^(-?\d+(?:\.\d+)?)%$")
_UNKNOWN_SUBCOMMAND_MARKERS = (
    'unexpected argument "usage"',
    "unexpected arguments: usage",
    "unknown command",
    "unknown subcommand",
    "unknown flag: --json",
    "flag provided but not defined: -json",
    "flag provided but not defined: --json",
)
_AUTH_MARKERS = (
    "authentication required",
    "not signed in",
    "sign in required",
    "not logged in",
    "please log in",
    "please sign in",
    "agy login",
    "antigravity login",
    "agy acp --login",
)
_NO_QUOTA_MARKERS = ("quota is not available", "no account quota", "has no quota")


@dataclass(frozen=True)
class QuotaBucket:
    """One quota window bucket within a model group."""

    id: str
    name: str
    window: str | None = None
    remaining_fraction: float | None = None
    remaining_amount: int | float | None = None
    disabled: bool = False
    reset_time: str | None = None
    description: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "window": self.window,
            "remaining_fraction": self.remaining_fraction,
            "remaining_amount": self.remaining_amount,
            "disabled": self.disabled,
            "reset_time": self.reset_time,
            "description": self.description,
        }


@dataclass(frozen=True)
class QuotaGroup:
    """A model family sharing one set of quota buckets."""

    name: str
    description: str | None = None
    buckets: tuple[QuotaBucket, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "buckets": [b.to_dict() for b in self.buckets],
        }


@dataclass(frozen=True)
class AgyQuota:
    """Parsed account quota answer from ``agy``."""

    groups: tuple[QuotaGroup, ...]
    description: str | None = None
    remaining_credits: int | float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "description": self.description,
            "remaining_credits": self.remaining_credits,
            "groups": [g.to_dict() for g in self.groups],
        }


def strip_ansi(text: str) -> str:
    """Remove terminal escape sequences and collapse whitespace."""
    cleaned = _ANSI_RE.sub("", text or "")
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    return " ".join(lines)


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _fraction(value: Any) -> float | None:
    num = _number(value)
    if num is None:
        return None
    return max(0.0, min(1.0, float(num)))


def _opt_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "bucket"


def _parse_bucket(
    raw: dict[str, Any], group_name: str, index: int
) -> QuotaBucket | None:
    name = _opt_str(raw.get("name")) or _opt_str(raw.get("id"))
    if not name:
        return None
    bucket_id = _opt_str(raw.get("id")) or f"{_slug(group_name)}-{_slug(name)}-{index}"
    return QuotaBucket(
        id=bucket_id,
        name=name,
        window=_opt_str(raw.get("window")),
        remaining_fraction=_fraction(raw.get("remaining_fraction")),
        remaining_amount=_number(raw.get("remaining_amount")),
        disabled=bool(raw.get("disabled")),
        reset_time=_opt_str(raw.get("reset_time")),
        description=_opt_str(raw.get("description")),
    )


def _groups_from_tsv(response: str) -> tuple[QuotaGroup, ...]:
    """Fallback parser for tab-separated ``Group\\tBucket\\tValue\\tReset`` lines."""
    by_group: dict[str, list[QuotaBucket]] = {}
    for line in response.splitlines():
        if "\t" not in line:
            continue
        parts = [part.strip() for part in line.split("\t")]
        if len(parts) < 3 or not parts[0] or not parts[1]:
            continue
        group_name, bucket_name, status = parts[0], parts[1], parts[2]
        reset_time = parts[3] if len(parts) > 3 and parts[3] else None
        disabled = status.lower() == "disabled"
        fraction: float | None = None
        amount: int | float | None = None
        pct = _PCT_RE.match(status)
        counted = _COUNT_RE.match(status)
        if pct:
            fraction = _fraction(float(pct[1]) / 100.0)
        elif counted:
            amount = _number(float(counted[1]))
        buckets = by_group.setdefault(group_name, [])
        buckets.append(
            QuotaBucket(
                id=f"{_slug(group_name)}-{_slug(bucket_name)}-{len(buckets)}",
                name=bucket_name,
                remaining_fraction=fraction,
                remaining_amount=amount,
                disabled=disabled,
                reset_time=reset_time,
            )
        )
    return tuple(
        QuotaGroup(name=name, buckets=tuple(buckets))
        for name, buckets in by_group.items()
    )


def _extract_json(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped:
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    for line in reversed(text.splitlines()):
        candidate = line.strip()
        if not candidate.startswith("{"):
            continue
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            continue
    raise AgyProcessError(
        f"Cannot read agy usage JSON output: {strip_ansi(text)[:200] or 'empty output'}"
    )


def _classify_error(message: str) -> AgyError:
    clean = strip_ansi(message) or "agy usage failed"
    lowered = clean.lower()
    if any(marker in lowered for marker in _AUTH_MARKERS):
        return AcpAuthRequired(clean)
    if any(marker in lowered for marker in _NO_QUOTA_MARKERS):
        return AgyNoQuotaError(clean)
    return AgyError(clean)


def parse_quota_output(stdout: str) -> AgyQuota:
    """Parse structured JSON emitted by ``agy usage --json`` or ``-p /usage``."""
    payload = _extract_json(stdout)
    status = str(payload.get("status") or "").upper()
    if status and status != "SUCCESS":
        err = payload.get("error") or payload.get("response") or f"status {status}"
        if isinstance(err, dict):
            err = err.get("message") or err.get("short_error") or json.dumps(err)
        raise _classify_error(str(err))

    command = payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    data = data if isinstance(data, dict) else {}

    groups: list[QuotaGroup] = []
    for raw_group in data.get("groups") or []:
        if not isinstance(raw_group, dict):
            continue
        group_name = _opt_str(raw_group.get("name"))
        if not group_name:
            continue
        buckets = tuple(
            bucket
            for idx, item in enumerate(raw_group.get("buckets") or [])
            if isinstance(item, dict)
            and (bucket := _parse_bucket(item, group_name, idx)) is not None
        )
        groups.append(
            QuotaGroup(
                name=group_name,
                description=_opt_str(raw_group.get("description")),
                buckets=buckets,
            )
        )

    if not groups and isinstance(payload.get("response"), str):
        groups = list(_groups_from_tsv(payload["response"]))

    return AgyQuota(
        groups=tuple(groups),
        description=_opt_str(data.get("description")),
        remaining_credits=_number(data.get("remaining_credits")),
    )


def _is_unknown_usage_subcommand(stdout: str, stderr: str) -> bool:
    combined = f"{strip_ansi(stdout)} {strip_ansi(stderr)}".lower()
    return any(marker in combined for marker in _UNKNOWN_SUBCOMMAND_MARKERS)


async def _run_agy_command(
    binary: str, args: tuple[str, ...], cwd: str
) -> tuple[int, str, str]:
    try:
        proc = await start_program(
            binary,
            *args,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise AgyProcessError(f"Cannot run {binary} {' '.join(args)}: {exc}") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), QUOTA_TIMEOUT)
    except asyncio.TimeoutError as exc:
        raise AgyProcessError(
            f"{binary} {' '.join(args)} did not answer in time"
        ) from exc
    finally:
        await end_program(proc)
    return (
        proc.returncode or 0,
        out.decode("utf-8", "replace"),
        err.decode("utf-8", "replace"),
    )


def _failure_message(code: int, stdout: str, stderr: str) -> str:
    if stdout.strip().startswith("{"):
        try:
            payload = json.loads(stdout.strip())
            if isinstance(payload, dict):
                err = payload.get("error") or payload.get("response")
                if isinstance(err, dict):
                    msg = err.get("message") or err.get("short_error")
                    if msg:
                        return str(msg)
                elif isinstance(err, str) and err.strip():
                    return err
        except ValueError:
            pass
    text = strip_ansi(stderr) or strip_ansi(stdout)
    return text or f"agy usage exited with {code}"


async def read_quota(binary: str | None = None) -> AgyQuota:
    """Run ``agy usage --json`` (or ``-p /usage`` on older agy) and parse it.

    An agy below the supported version is refused before it is asked.
    """
    resolved = find_agy(binary)
    version = await check_agy_version(resolved)
    try:
        return await _ask_quota(resolved)
    except AcpAuthRequired as exc:
        exc.command = sign_in_command(version)
        raise


async def _ask_quota(binary: str) -> AgyQuota:
    with tempfile.TemporaryDirectory(
        prefix="kt-agy-quota-", ignore_cleanup_errors=True
    ) as cwd:
        code, out, err = await _run_agy_command(binary, ("usage", "--json"), cwd)
        if code != 0 and _is_unknown_usage_subcommand(out, err):
            code, out, err = await _run_agy_command(
                binary, ("-p", "/usage", "--output-format", "json"), cwd
            )
    if code != 0:
        raise _classify_error(_failure_message(code, out, err))
    return parse_quota_output(out)


class QuotaCache:
    """What agy answered per binary, a failure too, kept for ``ttl`` seconds.

    One agy is asked at a time; ``force`` asks again before the time is over.
    """

    def __init__(self, fetch=read_quota, ttl: float = CACHE_SECONDS):
        self._fetch = fetch
        self._ttl = ttl
        self._key: str | None = None
        self._value: AgyQuota | None = None
        self._error: Exception | None = None
        self._stamp: float | None = None
        self._task: asyncio.Task | None = None
        self._task_key: str | None = None

    def _is_fresh(self, binary: str | None) -> bool:
        return (
            self._stamp is not None
            and self._key == binary
            and time.monotonic() - self._stamp < self._ttl
        )

    def forget(self) -> None:
        """Let the next one who wants the quota ask agy, whatever was answered."""
        self._stamp = None

    async def get(self, binary: str | None = None, *, force: bool = False) -> AgyQuota:
        if not force and self._is_fresh(binary):
            if self._error is not None:
                raise self._error.with_traceback(None)
            return self._value
        running = self._task is not None and not self._task.done()
        if not running or self._task_key != binary:
            self._task = asyncio.ensure_future(self._ask(binary))
            # Whoever asked may be gone when it fails.
            self._task.add_done_callback(
                lambda task: task.cancelled() or task.exception()
            )
            self._task_key = binary
        return await asyncio.shield(self._task)

    async def _ask(self, binary: str | None) -> AgyQuota:
        value = error = None
        try:
            value = await self._fetch(binary)
        except Exception as exc:
            logger.warning("agy quota read failed", error=str(exc)[:200])
            error = exc
        self._key, self._value, self._error = binary, value, error
        self._stamp = time.monotonic()
        if error is not None:
            raise error
        return value


QUOTA_CACHE = QuotaCache()
