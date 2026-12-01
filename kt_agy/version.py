"""The supported ``agy`` version range and the start-up version check."""

import asyncio
import re

from kt_agy.errors import AgyProcessError, AgyVersionError

MIN_AGY_VERSION = (1, 5, 0)
VERSION_TIMEOUT = 15.0
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def parse_version(text: str) -> tuple[int, int, int]:
    """The first ``X.Y.Z`` found in ``agy --version`` output."""
    match = _VERSION_RE.search(text)
    if match is None:
        raise AgyVersionError(f"Cannot read an agy version from {text.strip()!r}")
    return int(match[1]), int(match[2]), int(match[3])


def format_version(version: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in version)


def require_supported(version: tuple[int, int, int]) -> None:
    """Raise ``AgyVersionError`` when ``version`` is below the supported floor."""
    if version < MIN_AGY_VERSION:
        raise AgyVersionError(
            f"agy {format_version(version)} is too old: kt-agy needs agy >= "
            f"{format_version(MIN_AGY_VERSION)}. Run `agy update`."
        )


async def read_version(binary: str) -> tuple[int, int, int]:
    """Run ``agy --version`` and parse it."""
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            "--version",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise AgyProcessError(f"Cannot run {binary} --version: {exc}") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), VERSION_TIMEOUT)
    except asyncio.TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise AgyProcessError(f"{binary} --version did not answer in time") from exc
    if proc.returncode != 0:
        raise AgyProcessError(
            f"{binary} --version exited with {proc.returncode}",
            err.decode("utf-8", "replace").strip(),
        )
    return parse_version(out.decode("utf-8", "replace"))


async def check_agy_version(binary: str) -> tuple[int, int, int]:
    """The installed version, after checking it is supported."""
    version = await read_version(binary)
    require_supported(version)
    return version
