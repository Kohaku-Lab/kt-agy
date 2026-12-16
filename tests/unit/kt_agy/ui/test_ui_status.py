"""``kt_agy/ui/status.py``: the agy status shown in Settings."""

from kt_agy.creature.home import homes_root
from kt_agy.discovery import AgyModel, AgyProbe, ProbeCache
from kt_agy.errors import AcpAuthRequired
from kt_agy.ui.status import LOGIN_COMMAND, check_status


def scripted(result):
    calls = []

    async def fetch(binary):
        calls.append(binary)
        if isinstance(result, BaseException):
            raise result
        return result

    return ProbeCache(fetch), calls


async def test_signed_in_agy_with_tier_and_models(fake_agy, monkeypatch):
    monkeypatch.setenv("KT_AGY_BIN", str(fake_agy.binary))
    status = await check_status(None, cache=ProbeCache())
    assert status["found"] and status["source"] == "KT_AGY_BIN"
    assert status["binary"] == str(fake_agy.binary)
    assert (status["version"], status["min_version"]) == ("1.5.20", "1.5.0")
    assert status["supported"] is True
    assert status["signed_in"] is True and status["tier"] == "Fake Tier"
    assert status["default_model"] == "gemini-4-neon"
    assert [m["id"] for m in status["models"]] == [
        "gemini-4-neon",
        "gemini-4-hydrogen",
        "claude-opus-5-5",
        "gemini-pro-orchestrator",
    ]
    assert status["models"][2]["thought_levels"] == ["low", "medium", "high"]
    assert status["thought_levels"] == ["low", "high", "xhigh", "medium"]
    assert status["error"] is None and status["login_command"] == LOGIN_COMMAND
    assert fake_agy.received("session/prompt") == []
    assert len(fake_agy.received("session/new")) == 1
    assert not homes_root().exists()


async def test_cached_probe_and_forced_refresh(fake_agy):
    cache, calls = scripted(AgyProbe(models=(AgyModel("m", "M", ("low",)),)))
    path = str(fake_agy.binary)
    first = await check_status(path, cache=cache)
    await check_status(path, cache=cache)
    assert calls == [path]
    assert first["source"] == "agy_path" and first["agy_path"] == path
    await check_status(path, cache=cache, force=True)
    assert calls == [path, path]


async def test_not_signed_in(fake_agy):
    cache, _ = scripted(AcpAuthRequired("Authentication required"))
    status = await check_status(str(fake_agy.binary), cache=cache)
    assert status["signed_in"] is False and status["error"] is None
    assert status["models"] == []


async def test_probe_failure_is_reported(fake_agy):
    cache, _ = scripted(RuntimeError("agy acp failed to initialize"))
    status = await check_status(str(fake_agy.binary), cache=cache)
    assert status["signed_in"] is None
    assert status["error"] == "agy acp failed to initialize"


async def test_old_agy_is_not_probed(fake_agy):
    fake_agy.version("1.4.9")
    cache, calls = scripted(AgyProbe(models=()))
    status = await check_status(str(fake_agy.binary), cache=cache)
    assert status["version"] == "1.4.9" and status["supported"] is False
    assert status["signed_in"] is None and calls == []


async def test_missing_binary(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("KT_AGY_BIN", raising=False)
    cache, calls = scripted(AgyProbe(models=()))
    status = await check_status(None, cache=cache)
    assert status["found"] is False and "Cannot find the agy binary" in status["error"]
    status = await check_status(str(tmp_path / "nope"), cache=cache)
    assert status["found"] is False and "agy_path" in status["error"]
    assert calls == []
