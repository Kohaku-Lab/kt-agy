"""``kt_agy/creature/status.py`` and ``registry.py``: the dashboard's view of a creature."""

import asyncio
from contextlib import closing
from pathlib import Path

import pytest

from kohakuterrarium.session.store import SessionStore

from kt_agy.creature import registry
from kt_agy.creature.home import read_session_marker
from kt_agy.creature.turn import AgyTurn
from kt_agy.workspace.layout import AgyHome

from agy_helpers import build_agy


@pytest.fixture
def store(tmp_path):
    with closing(SessionStore(str(tmp_path / "agy.kohakutr"))) as s:
        yield s


async def test_snapshot_registry_and_session_marker(agy, tmp_path, store):
    creature, _ = build_agy(
        tmp_path, extra_body={"thought_level": "low", "mode": "auto"}
    )
    creature.attach_session_store(store)
    assert creature not in registry.live_creatures()
    async with creature:
        assert creature in registry.live_creatures()
        assert creature.agy_snapshot()["agy_session_id"] is None
        await creature.run("echo hi")
        snap = creature.agy_snapshot()
        assert snap["activity"] == "idle"
        assert snap["agy_session_id"] == "s-1"
        assert (snap["model"], snap["thought_level"], snap["mode"]) == (
            "gemini-4-hydrogen",
            "low",
            "auto",
        )
        assert snap["prompt_mode"] == "append"
        assert isinstance(snap["pid"], int)
        assert snap["usage"]["context_used"] > 0
        assert snap["usage"]["context_size"] > snap["usage"]["context_used"]
        assert snap["usage"]["total_tokens"] == 42
        home = AgyHome(Path(snap["home"]))
        assert registry.live_home_roots() == {home.root.resolve()}
        marker = read_session_marker(home)
        assert marker["store"] == store.path and marker["creature"] == "agyc"
    assert creature not in registry.live_creatures()
    assert registry.live_home_roots() == set()
    assert read_session_marker(home)["store"] == store.path


async def test_activity_states(agy, tmp_path):
    creature, _ = build_agy(tmp_path)
    assert creature.agy_activity() == "stopped"
    async with creature:
        assert creature.agy_activity() == "idle"
        loop = asyncio.get_running_loop()
        first, second = loop.create_future(), loop.create_future()
        creature._agy_turn = AgyTurn(session=None, requests=[first])
        assert creature.agy_activity() == "turn"
        creature._agy_turn.requests.append(second)
        assert creature.agy_activity() == "steering"
        creature._agy_approvals._open.add(first)
        assert creature.agy_activity() == "approval"
        creature._agy_approvals._open.clear()
        creature._agy_turn.finished = True
        assert creature.agy_activity() == "idle"
        creature._agy_turn = None
    assert creature.agy_activity() == "stopped"


async def test_no_marker_without_a_store(agy, tmp_path):
    creature, _ = build_agy(tmp_path)
    async with creature:
        await creature.run("echo hi")
        home = AgyHome(Path(creature.agy_snapshot()["home"]))
        assert read_session_marker(home) is None
    assert not home.root.exists()


async def test_a_failed_open_is_not_tracked(agy, tmp_path):
    agy.mode("badproto")
    creature, _ = build_agy(tmp_path)
    async with creature:
        assert creature._agy_home is not None
        assert creature not in registry.live_creatures()
        assert registry.live_home_roots() == set()
        result = await creature.run("echo hi", raise_on_error=False)
        assert result.status == "error"
    assert creature not in registry.live_creatures()
