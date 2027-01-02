"""One computer is one installation of agy, whatever the number of homes."""

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from kt_agy.creature.home import copy_home, new_home
from kt_agy.discovery import discovery_home
from kt_agy.workspace.installation import kept_file
from kt_agy.workspace.layout import AgyHome, users_app_data

USERS = ("11111111-1111-4111-8111-111111111111", "aaaaaaaa-1111-4111-8111-111111111111")
OTHER = ("22222222-2222-4222-8222-222222222222", "bbbbbbbb-2222-4222-8222-222222222222")
REST = "post_onboarding: {\n  completed_steps: MANAGER_WELCOME\n}\n"
AFTER = "migrations: {\n  key: 3\n}\n"

PREPARE = """
import sys
from kt_agy.creature.home import new_home
print("ready", flush=True)
sys.stdin.readline()
print(new_home("p").prepare().root, flush=True)
"""


def agy_writes(app_data: Path, ids: tuple[str, str]) -> Path:
    """``ids`` in ``app_data`` as agy itself keeps them."""
    app_data.mkdir(parents=True, exist_ok=True)
    (app_data / "installation_id").write_bytes(ids[0].encode())
    state = f'{REST}installation_uuid:  "{ids[1]}"\n{AFTER}'
    (app_data / "jetski_state.pbtxt").write_bytes(state.encode())
    return app_data


def ids_in(app_data: Path) -> tuple[str, str]:
    state = (app_data / "jetski_state.pbtxt").read_text()
    [line] = [x for x in state.splitlines() if x.startswith("installation_uuid:")]
    return (app_data / "installation_id").read_text(), line.split('"')[1]


def test_every_home_has_the_ids_of_the_users_own_agy():
    theirs = agy_writes(users_app_data(), USERS)
    before = {path.name: path.read_bytes() for path in theirs.iterdir()}
    used = new_home("used")
    agy_writes(used.app_data_dir, OTHER)
    copied = copy_home(used, new_home("copied"))
    for home in (new_home("fresh"), used, copied, discovery_home()):
        assert ids_in(home.prepare().app_data_dir) == USERS
    state = (used.app_data_dir / "jetski_state.pbtxt").read_text()
    assert state.startswith(REST) and state.endswith(AFTER)
    assert {path.name: path.read_bytes() for path in theirs.iterdir()} == before

    # Their agy begins anew: creatures follow at their next start, and not before.
    shutil.rmtree(theirs)
    assert ids_in(used.prepare().app_data_dir) == USERS
    agy_writes(theirs, OTHER)
    assert ids_in(used.app_data_dir) == USERS
    assert ids_in(used.prepare().app_data_dir) == OTHER


def test_homes_that_start_at_the_same_moment_share_the_ids_that_kt_keeps():
    others = [
        subprocess.Popen(
            [sys.executable, "-c", PREPARE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
        for _ in range(3)
    ]
    assert [other.stdout.readline().strip() for other in others] == ["ready"] * 3
    homes = [new_home(f"t{i}") for i in range(8)]
    threads = [threading.Thread(target=home.prepare) for home in homes]
    for other in others:
        other.stdin.write("\n")
        other.stdin.flush()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    roots = [Path(other.communicate(timeout=60)[0].strip()) for other in others]
    found = {ids_in(AgyHome(root).app_data_dir) for root in roots}
    assert len(found | {ids_in(home.app_data_dir) for home in homes}) == 1
    assert not users_app_data().exists()
    assert [p.name for p in kept_file().parent.glob("installation*")] == [
        "installation.json"
    ]


@pytest.mark.parametrize("users", ["", "abc", f"{USERS[0]}\n", "\udcff"])
def test_an_id_that_agy_would_not_take_does_not_count(users):
    theirs = agy_writes(users_app_data(), USERS)
    first = ids_in(new_home("a").prepare().app_data_dir)
    (theirs / "installation_id").write_bytes(users.encode("utf-8", "surrogateescape"))
    assert ids_in(new_home("b").prepare().app_data_dir) == first == USERS


def test_damaged_and_read_only_files_are_written_anew():
    home = new_home("a").prepare()
    kept_file().write_text("{")
    (home.app_data_dir / "jetski_state.pbtxt").write_bytes(b'x: "\xff"')
    (home.app_data_dir / "installation_id").write_text("")
    for name in ("jetski_state.pbtxt", "installation_id"):
        (home.app_data_dir / name).chmod(0o400)
    home.prepare()
    state = (home.app_data_dir / "jetski_state.pbtxt").read_bytes()
    assert state.startswith(b'x: "\xff"\ninstallation_uuid: "')
    assert sorted(json.loads(kept_file().read_text())) == [
        "installation_id",
        "installation_uuid",
    ]
    assert (home.app_data_dir / "installation_id").read_text() == json.loads(
        kept_file().read_text()
    )["installation_id"]


def test_a_home_starts_where_kt_can_keep_nothing():
    agy_writes(users_app_data(), USERS)
    kept_file().mkdir(parents=True)
    assert ids_in(new_home("a").prepare().app_data_dir) == USERS
    shutil.rmtree(users_app_data())
    assert new_home("b").prepare().mcp_config_file.exists()
