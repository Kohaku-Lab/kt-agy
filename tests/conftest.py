"""Shared fixtures: isolation from the operator's setup, and a scripted fake ``agy``.

Every test gets a tmp ``KT_CONFIG_DIR``, ``CODEX_HOME`` and (except ``live``
tests, whose real agy needs the user's own sign-in) ``HOME``; KT's LLM seam
routes every provider factory to ``ScriptedLLM`` and makes building a real
provider raise, so no test can reach a real model, credential or login.
"""

import importlib.util
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

_SESSION_CONFIG = Path(tempfile.mkdtemp(prefix="kt-agy-tests-"))
os.environ["KT_CONFIG_DIR"] = str(_SESSION_CONFIG / "kt")
os.environ["CODEX_HOME"] = str(_SESSION_CONFIG / "codex")

import pytest  # noqa: E402

from kohakuterrarium.llm.presets import catalog as presets_mod  # noqa: E402
from kohakuterrarium.llm.profiles.api_keys import PROVIDER_KEY_MAP  # noqa: E402
from kohakuterrarium.packages.locations import write_link  # noqa: E402
from kohakuterrarium.testing.llm_seam import (  # noqa: E402
    forbid_real_providers,
    install_llm_seam,
)

# KohakuTerrarium 2.2 has them in another place.
try:
    from kohakuterrarium.llm.discovery.endpoints import CATALOG_KEY_ENVS
except ImportError:
    from kohakuterrarium.llm.catalog_endpoints import CATALOG_KEY_ENVS

FAKE_AGY = Path(__file__).parent / "fakes" / "fake_agy.py"


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """KT config (and so KT's log file and the agy homes) under tmp."""
    monkeypatch.setenv("KT_CONFIG_DIR", str(tmp_path / "kt"))
    return tmp_path / "kt"


@pytest.fixture(autouse=True)
def isolated_home(request, tmp_path_factory, monkeypatch):
    """A private HOME / XDG dirs / CODEX_HOME; live tests keep the real HOME."""
    root = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("CODEX_HOME", str(root / ".codex"))
    if request.node.get_closest_marker("live") is not None:
        return root
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(root))
    for name, sub in (
        ("XDG_CONFIG_HOME", ".config"),
        ("XDG_DATA_HOME", ".local/share"),
        ("XDG_STATE_HOME", ".local/state"),
        ("XDG_CACHE_HOME", ".cache"),
    ):
        monkeypatch.setenv(name, str(root / sub))
    return root


@pytest.fixture(autouse=True)
def no_real_llm(monkeypatch):
    """Every provider factory returns ``ScriptedLLM``; real providers and logins raise."""

    async def refuse_login(*args, **kwargs):
        raise AssertionError("a test tried to start a real provider login")

    # KohakuTerrarium 3.0 has the login in a module of its own.
    new = importlib.util.find_spec("kohakuterrarium.llm.codex.sign_in") is not None
    for module in ("sign_in.flow",) if new else ("auth", "provider"):
        place = f"kohakuterrarium.llm.codex.{module}.oauth_login"
        monkeypatch.setattr(place, refuse_login)
    for name in set(PROVIDER_KEY_MAP.values()) | set(CATALOG_KEY_ENVS.values()):
        monkeypatch.delenv(name, raising=False)
    seam = install_llm_seam(monkeypatch)
    forbid_real_providers(monkeypatch.setattr)
    return seam


class FakeAgy:
    """An executable ``agy`` stand-in plus the log of what it received."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch):
        self.binary = folder / "agy"
        self.log = folder / "fake_agy.jsonl"
        self.usage_log = folder / "fake_agy_usage.jsonl"
        if os.name == "nt":
            self.binary = folder / "agy.cmd"
            line = f'@"{sys.executable}" -X utf8 "{FAKE_AGY}" %*\n'
        else:
            line = f"#!{sys.executable}\n" + FAKE_AGY.read_text(encoding="utf-8")
        self.binary.write_text(line, encoding="utf-8")
        self.binary.chmod(self.binary.stat().st_mode | stat.S_IXUSR)
        self._monkeypatch = monkeypatch
        monkeypatch.setenv("FAKE_AGY_LOG", str(self.log))
        monkeypatch.setenv("FAKE_AGY_USAGE_LOG", str(self.usage_log))
        monkeypatch.delenv("FAKE_AGY_MODE", raising=False)
        monkeypatch.delenv("FAKE_AGY_QUOTA", raising=False)
        monkeypatch.delenv("FAKE_AGY_VERSION", raising=False)

    def mode(self, value: str) -> None:
        self._monkeypatch.setenv("FAKE_AGY_MODE", value)

    def quota(self, value: str) -> None:
        self._monkeypatch.setenv("FAKE_AGY_QUOTA", value)

    def version(self, value: str) -> None:
        self._monkeypatch.setenv("FAKE_AGY_VERSION", value)

    def usage_calls(self) -> list[list[str]]:
        if not self.usage_log.exists():
            return []
        return [
            json.loads(line)["argv"]
            for line in self.usage_log.read_text(encoding="utf-8").splitlines()
        ]

    def received(self, method: str | None = None) -> list[dict]:
        if not self.log.exists():
            return []
        messages = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [m for m in messages if method is None or m.get("method") == method]


@pytest.fixture
def fake_agy(tmp_path, monkeypatch):
    folder = tmp_path / "fakebin"
    folder.mkdir()
    return FakeAgy(folder, monkeypatch)


REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def kt_agy_installed(isolated_config, monkeypatch):
    """kt-agy linked as an installed KT package; preset caches reset."""
    (isolated_config / "packages").mkdir(parents=True, exist_ok=True)
    write_link("kt-agy", REPO_ROOT)
    monkeypatch.setattr(presets_mod, "_all_presets_cache", None)
    monkeypatch.setattr(presets_mod, "_all_presets_key", None)
    return isolated_config


@pytest.fixture
def agy_on_path(fake_agy, monkeypatch):
    """The fake agy first on PATH, as a user's install would be."""
    monkeypatch.delenv("KT_AGY_BIN", raising=False)
    monkeypatch.setenv(
        "PATH", f"{fake_agy.binary.parent}{os.pathsep}{os.environ['PATH']}"
    )
    return fake_agy
