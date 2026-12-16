"""``kt_agy/creature/home.py``: per-creature agy homes under the KT config dir."""

import json
import os
import subprocess
import sys

import pytest

from kt_agy.acp.process import PID_MARKER
from kt_agy.creature.home import (
    HomeError,
    HomeInUseError,
    has_live_process,
    homes_root,
    list_homes,
    new_home,
    read_session_marker,
    remove_home,
    remove_saved_home,
    saved_home,
    write_session_marker,
)
from kt_agy.workspace.layout import AgyHome

if sys.platform == "win32":
    import _winapi


def test_new_home_is_unique_and_under_the_config_dir(isolated_config):
    first, second = new_home("my creature/../x"), new_home("my creature/../x")
    assert first.root != second.root
    assert first.root.parent == isolated_config / "kt-agy" / "creatures"
    assert first.root.name.startswith("my-creature-..-x-")
    assert new_home("///").root.name.startswith("creature-")


def test_saved_home_only_when_it_exists(isolated_config):
    home = new_home("a").prepare()
    assert saved_home(str(home.root)).root == home.root
    assert saved_home(str(home.root / "missing")) is None
    assert saved_home(None) is None and saved_home("") is None


def test_remove_home_only_inside_the_homes_root(isolated_config, tmp_path):
    home = new_home("a").prepare()
    remove_home(home)
    assert not home.root.exists()
    outside = AgyHome(tmp_path / "elsewhere").prepare()
    remove_home(outside)
    assert outside.root.is_dir()
    assert homes_root().is_dir()


def pid_record(home: AgyHome, pid: int, owner: int) -> None:
    home.pid_dir.mkdir(parents=True, exist_ok=True)
    record = {"marker": PID_MARKER, "pid": pid, "owner": owner, "binary": "agy"}
    (home.pid_dir / f"{pid}.json").write_text(json.dumps(record))


def dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_session_marker_round_trip(isolated_config):
    home = new_home("a").prepare()
    assert read_session_marker(home) is None
    write_session_marker(home, "/s/a.kohakutr", "a")
    record = read_session_marker(home)
    assert record["store"] == "/s/a.kohakutr" and record["creature"] == "a"
    (home.kt_dir / "session.json").write_text("[1]")
    assert read_session_marker(home) is None


def test_list_homes_reports_size_use_and_session_state(isolated_config, tmp_path):
    assert list_homes(set()) == []
    store = tmp_path / "kept.kohakutr"
    store.write_text("x")
    kept, gone, legacy, running = (new_home(n).prepare() for n in "abcd")
    write_session_marker(kept, str(store), "a")
    write_session_marker(gone, str(tmp_path / "deleted.kohakutr"), "b")
    (legacy.app_data_dir).mkdir()
    (legacy.app_data_dir / "conv.db").write_bytes(b"0" * 5000)
    os.utime(legacy.app_data_dir / "conv.db", (2_000_000_000, 2_000_000_000))
    (homes_root() / "stray.txt").write_text("not a home")
    rows = {row["name"]: row for row in list_homes({running.root.resolve()})}
    assert set(rows) == {h.root.name for h in (kept, gone, legacy, running)}
    assert rows[kept.root.name]["session"] == "present"
    assert rows[kept.root.name]["creature"] == "a"
    assert rows[gone.root.name]["session"] == "missing"
    assert rows[legacy.root.name]["session"] == "unknown"
    assert rows[legacy.root.name]["store"] is None
    assert rows[legacy.root.name]["size"] >= 5000
    assert rows[legacy.root.name]["last_used"] == 2_000_000_000
    assert [n for n, r in rows.items() if r["in_use"]] == [running.root.name]


def test_live_process_records(isolated_config):
    home = new_home("p").prepare()
    assert not has_live_process(home)
    pid_record(home, dead_pid(), dead_pid())
    assert not has_live_process(home)
    pid_record(home, dead_pid(), os.getppid())
    assert has_live_process(home)


def link_dir(link, target) -> None:
    """A directory link: a symlink, or a junction where Windows refuses symlinks."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        _winapi.CreateJunction(str(target), str(link))


def test_remove_saved_home_refuses_used_unknown_and_outside_names(
    isolated_config, tmp_path
):
    free, live, other = new_home("f").prepare(), new_home("l").prepare(), new_home("o")
    other.prepare()
    pid_record(other, dead_pid(), os.getppid())
    with pytest.raises(HomeInUseError):
        remove_saved_home(live.root.name, {live.root.resolve()})
    with pytest.raises(HomeInUseError):
        remove_saved_home(other.root.name, set())
    for name in ("", ".", "..", "x/../..", "missing"):
        with pytest.raises(HomeError):
            remove_saved_home(name, set())
    outside = tmp_path / "outside"
    outside.mkdir()
    link_dir(homes_root() / "link", outside)
    with pytest.raises(HomeError):
        remove_saved_home("link", set())
    assert outside.is_dir() and live.root.is_dir() and other.root.is_dir()
    assert remove_saved_home(free.root.name, {live.root.resolve()}) == (
        homes_root().resolve() / free.root.name
    )
    assert not free.root.exists()
