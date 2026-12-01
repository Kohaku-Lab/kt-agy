"""Model discovery from session/new and the llm_backends entry class."""

import asyncio

import pytest

from kohakuterrarium.errors import LLMNotConfiguredError
from kohakuterrarium.llm.discovery import DiscoveredModel

from kt_agy import discovery
from kt_agy.creature.defaults import save_defaults
from kt_agy.discovery import (
    AgyModel,
    AgyProbe,
    ProbeCache,
    fetch_models,
    models_from_options,
    probe_agy,
    tier_name,
)
from kt_agy.errors import AgyVersionError
from kt_agy.provider import AgyBackend
from kt_agy.variants import agy_variants

AGY_OPTIONS = [
    {
        "id": "model",
        "currentValue": "gemini-4-neon",
        "options": [
            {"value": "gemini-4-neon", "name": "Gemini 4 Neon"},
            {"value": "gemini-4-hydrogen", "name": "Gemini 4 Hydrogen"},
            {"value": "claude-opus-5-5", "name": "Claude Opus 5.5"},
            {"name": "no value"},
        ],
    },
    {
        "id": "thought_level",
        "options": [
            {"value": v, "name": v} for v in ("low", "medium", "high", "xhigh")
        ],
    },
    {"id": "mode", "options": [{"value": "default"}, {"value": "plan"}]},
]


def test_models_from_options():
    models = models_from_options(AGY_OPTIONS)
    assert [m.id for m in models] == [
        "gemini-4-neon",
        "gemini-4-hydrogen",
        "claude-opus-5-5",
    ]
    assert models[0] == AgyModel(
        "gemini-4-neon",
        "Gemini 4 Neon",
        ("low", "medium", "high", "xhigh"),
        None,
        ("default", "plan"),
    )
    current = [dict(AGY_OPTIONS[1], currentValue="medium"), AGY_OPTIONS[0]]
    assert models_from_options(current)[0].default_thought_level == "medium"
    unoffered = [dict(AGY_OPTIONS[1], currentValue="max"), AGY_OPTIONS[0]]
    assert models_from_options(unoffered)[0].default_thought_level is None
    assert models_from_options([]) == []


async def test_fetch_models_opens_and_closes_one_session(
    fake_agy, monkeypatch, isolated_config
):
    monkeypatch.setenv("KT_AGY_BIN", str(fake_agy.binary))
    models = await fetch_models()
    assert [m.id for m in models] == ["gemini-4-neon", "gemini-4-hydrogen"]
    assert models[0].thought_levels == ("low", "high", "xhigh")
    assert models[0].default_thought_level == "high"
    assert models[0].modes == ("default", "accept-edits", "auto", "plan")
    assert fake_agy.received("session/prompt") == []
    assert len(fake_agy.received("session/close")) == 1
    launch_home = discovery.discovery_home()
    assert launch_home.root == isolated_config / "kt-agy" / "discovery"
    assert launch_home.config_dir.is_dir()
    assert list(launch_home.pid_dir.iterdir()) == []


async def test_probe_reports_default_model_and_tier(fake_agy, monkeypatch):
    monkeypatch.setenv("KT_AGY_BIN", str(fake_agy.binary))
    probe = await probe_agy()
    assert probe.default_model == "gemini-4-neon"
    assert probe.tier == "Fake Tier"
    assert len(probe.models) == 2
    assert fake_agy.received("session/prompt") == []
    assert tier_name({}) is None
    assert tier_name({"antigravity": {"tier": {"id": "free"}}}) == "free"


def probe(model: str = "m") -> AgyProbe:
    return AgyProbe(models=(AgyModel(model, model.upper()),))


async def test_cache_shares_one_fetch_and_expires():
    calls = []
    gate = asyncio.Event()

    async def fetch(binary):
        calls.append(binary)
        await gate.wait()
        return probe()

    cache = ProbeCache(fetch, ttl=60)
    assert cache.peek() is None
    waiters = [asyncio.create_task(cache.get()) for _ in range(3)]
    await asyncio.sleep(0.01)
    gate.set()
    assert [len((await w).models) for w in waiters] == [1, 1, 1]
    await cache.get()
    assert calls == [None]
    assert cache.peek() is not None and cache.peek("/other") is None
    await cache.get(force=True)
    await cache.get("/other/agy")
    await cache.get("/other/agy")
    assert calls == [None, None, "/other/agy"]
    expired = ProbeCache(fetch, ttl=0)
    await expired.get()
    await expired.get()
    assert len(calls) == 5


async def test_cache_failure_is_retried():
    attempts = []

    async def fetch(binary):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("not signed in")
        return probe()

    cache = ProbeCache(fetch)
    with pytest.raises(RuntimeError):
        await cache.get()
    assert (await cache.get()).models[0].id == "m"


async def test_backend_discovers_and_refuses_model_steps(fake_agy, monkeypatch):
    monkeypatch.setenv("KT_AGY_BIN", str(fake_agy.binary))
    monkeypatch.setattr("kt_agy.provider.PROBE_CACHE", ProbeCache())
    found = await AgyBackend.discover_models(None)
    assert found[0] == DiscoveredModel(
        id="gemini-4-neon",
        name="Gemini 4 Neon",
        input_modalities=("text", "image"),
        output_modalities=("text",),
        reasoning_levels=("low", "high", "xhigh"),
        preset=agy_variants(("low", "high", "xhigh"), "high"),
    )
    groups = found[0].preset["variation_groups"]
    assert list(groups["thought_level"]) == ["low", "high", "xhigh"]
    assert found[0].preset["extra_body"] == {
        "thought_level": "high",
        "mode": "default",
        "sandbox": False,
    }
    with pytest.raises(
        LLMNotConfiguredError, match="cannot be a KohakuTerrarium model step"
    ):
        AgyBackend.from_profile(object())


def test_doctor(fake_agy, monkeypatch):
    monkeypatch.setenv("KT_AGY_BIN", str(fake_agy.binary))
    monkeypatch.setenv("PATH", "/nonexistent")
    assert AgyBackend.doctor() == f"agy 1.5.20 at {fake_agy.binary}"
    fake_agy.version("1.4.0")
    with pytest.raises(AgyVersionError):
        AgyBackend.doctor()


async def test_backend_uses_the_default_agy_path(fake_agy, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.delenv("KT_AGY_BIN", raising=False)
    seen = []

    async def fetch(binary):
        seen.append(binary)
        return probe("x")

    monkeypatch.setattr("kt_agy.provider.PROBE_CACHE", ProbeCache(fetch))
    save_defaults({"agy_path": str(fake_agy.binary)})
    assert [m.id for m in await AgyBackend.discover_models(None)] == ["x"]
    assert seen == [str(fake_agy.binary)]
    assert AgyBackend.doctor() == f"agy 1.5.20 at {fake_agy.binary}"
