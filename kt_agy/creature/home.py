"""Where an ``AgyCreature`` keeps its isolated agy home.

Each creature gets ``<KT config dir>/kt-agy/creatures/<name>-<id>``. The path
is saved in the harness state, so a resumed creature reopens the same home
(agy keeps its conversations there). A home whose creature never had a
session store is deleted when the creature stops. A home of a persisted
creature records its KT session file in ``kt/session.json``, so the
Settings dashboard can list homes whose KT session was deleted.
"""

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from kohakuterrarium.utils.config_dir import config_dir

from kt_agy.acp.process import PID_MARKER, pid_alive
from kt_agy.errors import AgyError
from kt_agy.workspace.layout import AgyHome

_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
AGENT_NAME = "kt-creature"


def homes_root() -> Path:
    return config_dir() / "kt-agy" / "creatures"


def new_home(creature_name: str) -> AgyHome:
    """A fresh home folder path for ``creature_name`` (not created yet)."""
    slug = _UNSAFE.sub("-", creature_name).strip("-.")[:40] or "creature"
    return AgyHome(homes_root() / f"{slug}-{uuid.uuid4().hex[:12]}")


def saved_home(path: str | None) -> AgyHome | None:
    """The home a saved harness state names, when it still exists."""
    if not path:
        return None
    root = Path(path)
    return AgyHome(root) if root.is_dir() else None


def remove_home(home: AgyHome) -> None:
    """Delete a home folder. Can be to_thread."""
    root = home.root.resolve()
    if root.parent != homes_root().resolve():
        return
    shutil.rmtree(root, ignore_errors=True)


class HomeError(AgyError, ValueError):
    """A saved home cannot be removed (unknown name, or still in use)."""


class HomeInUseError(HomeError):
    """The home belongs to a running agy creature."""


def session_marker(home: AgyHome) -> Path:
    return home.kt_dir / "session.json"


def write_session_marker(home: AgyHome, store_path: str, creature: str) -> None:
    """Record which KT session file owns ``home``. Can be to_thread."""
    home.kt_dir.mkdir(parents=True, exist_ok=True)
    record = {"store": store_path, "creature": creature, "saved_at": time.time()}
    tmp = session_marker(home).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record), encoding="utf-8")
    os.replace(tmp, session_marker(home))


def read_session_marker(home: AgyHome) -> dict[str, Any] | None:
    try:
        record = json.loads(session_marker(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def has_live_process(home: AgyHome) -> bool:
    """Whether a pid record names a running owner (any KT process) or agy."""
    if not home.pid_dir.is_dir():
        return False
    for record_file in home.pid_dir.glob("*.json"):
        try:
            record = json.loads(record_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("marker") != PID_MARKER:
            continue
        owner = int(record.get("owner", 0) or 0)
        if pid_alive(owner) or pid_alive(int(record.get("pid", 0) or 0)):
            return True
    return False


def _usage(root: Path) -> tuple[int, float]:
    """Total bytes and newest mtime under ``root``."""
    size, newest = 0, root.stat().st_mtime
    for folder, _, files in os.walk(root):
        for name in files:
            try:
                info = os.stat(os.path.join(folder, name), follow_symlinks=False)
            except OSError:
                continue
            size += info.st_size
            newest = max(newest, info.st_mtime)
    return size, newest


def list_homes(live_roots: set[Path]) -> list[dict[str, Any]]:
    """Every saved home with size, last use and KT session state. Can be to_thread.

    ``live_roots`` are the resolved homes of creatures running in this
    process. ``session`` is ``present`` / ``missing`` / ``unknown`` (no
    record: a home made before records were kept, or never saved).
    """
    root = homes_root()
    if not root.is_dir():
        return []
    rows = []
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or folder.is_symlink():
            continue
        home = AgyHome(folder)
        record = read_session_marker(home) or {}
        store = record.get("store") if isinstance(record.get("store"), str) else None
        session = "unknown" if not store else "present"
        if store and not Path(store).exists():
            session = "missing"
        size, last_used = _usage(folder)
        rows.append(
            {
                "name": folder.name,
                "path": str(folder),
                "size": size,
                "last_used": last_used,
                "creature": record.get("creature") or None,
                "store": store,
                "session": session,
                "in_use": folder.resolve() in live_roots or has_live_process(home),
            }
        )
    return rows


def remove_saved_home(name: str, live_roots: set[Path]) -> Path:
    """Delete the saved home ``name`` unless a creature uses it. Can be to_thread.

    Raises:
        HomeError: ``name`` is not a home folder directly under the homes root.
        HomeInUseError: A running creature (here or in another KT process) uses it.
    """
    root = homes_root().resolve()
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise HomeError(f"{name!r} is not a home name")
    folder = root / name
    if folder.is_symlink() or not folder.is_dir() or folder.resolve().parent != root:
        raise HomeError(f"no saved agy home {name!r}")
    if folder.resolve() in live_roots or has_live_process(AgyHome(folder)):
        raise HomeInUseError(f"agy home {name!r} belongs to a running creature")
    shutil.rmtree(folder)
    return folder
