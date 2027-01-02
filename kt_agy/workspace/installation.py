"""The ids by which agy knows this computer, the same in every home.

agy makes two for each folder it keeps its data in: ``installation_id``, which its reports
carry, and ``installation_uuid`` in its state file. A home of KT takes those of the user's
own agy. Where that has none, all homes share the ones that KT keeps in
``<KT config dir>/kt-agy/installation.json``, which also remembers the user's.

Every function is blocking (small file I/O) and can be to_thread.
"""

import json
import os
import re
import stat
import threading
import uuid
from pathlib import Path

from kohakuterrarium.utils.config_dir import config_dir
from kohakuterrarium.utils.logging import get_logger

logger = get_logger(__name__)

ID_FILE = "installation_id"
STATE_FILE = "jetski_state.pbtxt"
KEYS = ("installation_id", "installation_uuid")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_STATE_LINE = re.compile(r'^installation_uuid:[ \t]*"([^"\r\n]*)"', re.MULTILINE)
_LOCK = threading.Lock()


def kept_file() -> Path:
    return config_dir() / "kt-agy" / "installation.json"


def take_installation(app_data: Path, users: Path) -> None:
    """Give the home whose agy data is in ``app_data`` the ids of this computer.

    ``users`` is the data folder of the user's own agy, which is only read. agy must not run
    in the home: it reads the ids when it starts.
    """
    try:
        ids = _ids_of_this_computer(_ids_in(users))
        app_data.mkdir(parents=True, exist_ok=True)
        _put_ids(app_data, ids)
    except OSError as exc:
        logger.warning(
            "agy keeps an installation id of its own in this home",
            home=str(app_data.parent),
            error=str(exc),
        )


def _ids_of_this_computer(users: dict[str, str]) -> dict[str, str]:
    if len(users) == len(KEYS) and users == _kept():
        return users
    with _LOCK:
        try:
            kept = _kept() or _keep_new()
            ids = {**kept, **users}
            if ids != kept:
                _replace(kept_file(), json.dumps(ids, indent=2))
        except OSError:
            if len(users) < len(KEYS):
                raise
            ids = users
    return ids


def _is_id(value: object) -> bool:
    return isinstance(value, str) and _UUID.fullmatch(value) is not None


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _ids_in(app_data: Path) -> dict[str, str]:
    """The ids that agy keeps in ``app_data``; one it would not accept is left out."""
    line = _STATE_LINE.search(_read(app_data / STATE_FILE))
    found = (_read(app_data / ID_FILE), line[1] if line else "")
    return {key: value for key, value in zip(KEYS, found) if _is_id(value)}


def _kept() -> dict[str, str] | None:
    try:
        ids = json.loads(_read(kept_file()))
    except ValueError:
        return None
    if not isinstance(ids, dict) or not all(_is_id(ids.get(key)) for key in KEYS):
        return None
    return {key: ids[key] for key in KEYS}


def _keep_new() -> dict[str, str]:
    """Make ids and keep them, or take those that another KT kept in this moment."""
    path = kept_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    made = {key: str(uuid.uuid4()) for key in KEYS}
    if path.exists():
        _replace(path, json.dumps(made, indent=2))
        return made
    fresh = _beside(path)
    try:
        fresh.write_text(json.dumps(made, indent=2), encoding="utf-8")
        try:
            os.link(fresh, path)
        except FileExistsError:
            pass
        except OSError:
            # A file system without hard links.
            os.replace(fresh, path)
    finally:
        fresh.unlink(missing_ok=True)
    return _kept() or made


def _put_ids(app_data: Path, ids: dict[str, str]) -> None:
    """Write ``ids`` where agy looks for them; what else its state file says stays."""
    id_file, state_file = app_data / ID_FILE, app_data / STATE_FILE
    if _read(id_file) != ids["installation_id"]:
        _replace(id_file, ids["installation_id"])
    try:
        state = state_file.read_bytes().decode("utf-8", "surrogateescape")
    except FileNotFoundError:
        state = ""
    line = f'installation_uuid: "{ids["installation_uuid"]}"'
    found = _STATE_LINE.search(state)
    if found is None:
        text = state if not state or state.endswith("\n") else f"{state}\n"
        _replace(state_file, f"{text}{line}\n")
    elif found[1] != ids["installation_uuid"]:
        _replace(state_file, _STATE_LINE.sub(line, state, count=1))


def _beside(path: Path) -> Path:
    return path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}")


def _replace(path: Path, text: str) -> None:
    fresh = _beside(path)
    try:
        fresh.write_bytes(text.encode("utf-8", "surrogateescape"))
        if path.exists():
            mode = stat.S_IMODE(path.stat().st_mode) | stat.S_IWRITE
            fresh.chmod(mode)
            # Windows does not replace a read-only file.
            path.chmod(mode)
        os.replace(fresh, path)
    finally:
        fresh.unlink(missing_ok=True)
