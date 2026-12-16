"""Version floor, launch flags, process stop and orphan reaping."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kt_agy.acp.process import (
    AgyLaunch,
    AgyProcess,
    find_agy,
    locate_agy,
    pid_alive,
    reap_orphans,
)
from kt_agy.errors import AgyNotFoundError, AgyProcessError, AgyVersionError
from kt_agy.version import (
    check_agy_version,
    parse_version,
    read_version,
    require_supported,
)


def test_parse_and_floor():
    assert parse_version("agy 1.5.20\n") == (1, 5, 20)
    assert parse_version("Antigravity CLI v2.0.1 (abc)") == (2, 0, 1)
    with pytest.raises(AgyVersionError):
        parse_version("unknown")
    require_supported((1, 5, 0))
    require_supported((2, 0, 0))
    with pytest.raises(AgyVersionError, match=r"1\.4\.99 is too old.*>= 1\.5\.0"):
        require_supported((1, 4, 99))


async def test_read_version_from_binary(fake_agy):
    assert await read_version(str(fake_agy.binary)) == (1, 5, 20)
    fake_agy.version("0.9.1")
    with pytest.raises(AgyVersionError):
        await check_agy_version(str(fake_agy.binary))
    with pytest.raises(AgyProcessError):
        await read_version("/no/such/agy")


def test_find_agy(fake_agy, monkeypatch, tmp_path):
    assert find_agy(str(fake_agy.binary)) == str(fake_agy.binary)
    monkeypatch.setenv("KT_AGY_BIN", str(fake_agy.binary))
    assert find_agy() == str(fake_agy.binary)
    monkeypatch.delenv("KT_AGY_BIN")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    with pytest.raises(AgyNotFoundError):
        find_agy()
    monkeypatch.setenv("KT_AGY_BIN", str(fake_agy.binary))
    with pytest.raises(AgyNotFoundError, match="agy_path"):
        find_agy(str(tmp_path / "missing" / "agy"))


def test_locate_agy_names_its_source(fake_agy, monkeypatch, tmp_path):
    binary = str(fake_agy.binary)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert locate_agy(binary) == (binary, "agy_path")
    monkeypatch.setenv("KT_AGY_BIN", binary)
    assert locate_agy() == (binary, "KT_AGY_BIN")
    monkeypatch.delenv("KT_AGY_BIN")
    monkeypatch.setenv("PATH", str(fake_agy.binary.parent))
    assert locate_agy() == (binary, "PATH")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    local = tmp_path / "home" / ".local" / "bin"
    local.mkdir(parents=True)
    (local / "agy").symlink_to(fake_agy.binary)
    assert locate_agy() == (str(local / "agy"), "~/.local/bin")


def test_launch_argv_and_env(tmp_path):
    launch = AgyLaunch(
        binary="/bin/agy",
        cwd=tmp_path,
        add_dirs=[Path("/a"), Path("/b")],
        agent="kt-main",
        gemini_dir=Path("/g"),
        app_data_dir="appdata",
        include_default_customizations=False,
        sandbox=True,
        disable_telemetry=True,
        process_per_session=True,
        log_file=Path("/l.log"),
        extra_args=["--x"],
        env={"K": "V"},
    )
    assert launch.argv() == [
        "/bin/agy",
        "acp",
        "--add-dir",
        str(Path("/a")),
        "--add-dir",
        str(Path("/b")),
        "--agent",
        "kt-main",
        "--gemini-dir",
        str(Path("/g")),
        "--app-data-dir",
        "appdata",
        "--include-default-customizations=false",
        "--sandbox",
        "--disable-telemetry",
        "--process-per-session",
        "--log-file",
        str(Path("/l.log")),
        "--x",
    ]
    assert "--dangerously-skip-permissions" not in launch.argv()
    assert AgyLaunch(binary="a", cwd=tmp_path).argv() == ["a", "acp"]
    assert launch.environment()["K"] == "V"


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


async def test_reap_orphans_stops_only_orphaned_agy(fake_agy, tmp_path):
    fake_agy.mode("idle")
    pid_dir = tmp_path / "pids"
    orphan = AgyProcess(AgyLaunch(binary=str(fake_agy.binary), cwd=tmp_path), pid_dir)
    await orphan.start(check_version=False)
    record = pid_dir / f"{orphan.pid}.json"
    data = json.loads(record.read_text())
    assert data["owner"] == os.getpid()
    assert reap_orphans(pid_dir) == []
    data["owner"] = _dead_pid()
    record.write_text(json.dumps(data))
    (pid_dir / "999999.json").write_text(
        json.dumps(
            {"marker": "kt-agy", "pid": 999999, "owner": _dead_pid(), "binary": "x"}
        )
    )
    (pid_dir / "broken.json").write_text("{")
    live_owner = dict(data, pid=1, owner=os.getppid())
    (pid_dir / "1.json").write_text(json.dumps(live_owner))
    reaped = await asyncio.to_thread(reap_orphans, pid_dir)
    assert reaped == [orphan.pid]
    await asyncio.wait_for(orphan.proc.wait(), 10)
    assert sorted(p.name for p in pid_dir.iterdir()) == ["1.json"]
    await orphan.close()


async def test_reap_ignores_a_reused_pid(tmp_path):
    pid_dir = tmp_path / "pids"
    pid_dir.mkdir()
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        record = {
            "marker": "kt-agy",
            "pid": sleeper.pid,
            "owner": _dead_pid(),
            "binary": "/x/agy",
        }
        (pid_dir / f"{sleeper.pid}.json").write_text(json.dumps(record))
        assert reap_orphans(pid_dir) == []
        assert pid_alive(sleeper.pid)
        assert list(pid_dir.iterdir()) == []
    finally:
        sleeper.kill()
        sleeper.wait()
