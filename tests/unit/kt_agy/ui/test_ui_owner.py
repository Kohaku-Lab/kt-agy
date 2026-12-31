"""``kt_agy/ui/owner.py``: the package owner behind Settings → Antigravity (agy)."""

import asyncio
from dataclasses import dataclass

import pytest

from kohakuterrarium.modules.ui_owner import (
    OwnerArgumentError,
    OwnerForbiddenError,
    bind_publisher,
    owner_call,
    owner_state,
)

from kt_agy.creature.defaults import load_defaults
from kt_agy.discovery import ProbeCache
from kt_agy.quota import QuotaCache
from kt_agy.ui.owner import AgyUI
from kt_agy.ui.status import check_quota, check_status


@dataclass(frozen=True)
class Ctx:
    user_id: int | None = None
    role: str = "user"
    owner: str = "package:kt-agy"
    creature_id: str = ""
    multi_user: bool = False
    is_admin: bool = True


class Check:
    """A scripted ``check_status`` that records its calls."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.gate = asyncio.Event()
        self.gate.set()

    async def __call__(self, agy_path, *, force=False):
        self.calls.append((agy_path, force))
        await self.gate.wait()
        return {"found": True, "signed_in": True, "n": len(self.calls)}


class QuotaCheck(Check):
    """A scripted ``check_quota``: each answer has another amount of credits."""

    async def __call__(self, agy_path, *, force=False):
        self.calls.append((agy_path, force))
        await self.gate.wait()
        return {"available": True, "remaining_credits": len(self.calls)}


def recorder(owner):
    pushes = []
    bind_publisher(
        owner, lambda event, data, user_id: pushes.append((event, data, user_id))
    )
    return pushes


async def until(condition, timeout: float = 10.0) -> None:
    """Wait until ``condition()`` holds; the check starts after a worker thread."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.01)


async def test_first_view_checks_once_and_pushes():
    check = Check()
    check.gate.clear()
    owner = AgyUI(check, QuotaCheck())
    pushes = recorder(owner)
    state = await owner_state(owner, Ctx())
    assert state["status"] is None and state["checking"] is True
    assert state["defaults"] == {} and state["can_edit"] is True
    assert state["choices"]["mode"] == ["default", "accept-edits", "auto", "plan"]
    await owner_state(owner, Ctx())
    check.gate.set()
    await until(lambda: pushes and pushes[-1][1]["checking"] is False)
    assert check.calls == [(None, False)]
    event, data, user = pushes[-1]
    assert (event, user, data["checking"]) == ("state", None, False)
    assert data["status"]["signed_in"] is True
    state = await owner_state(owner, Ctx())
    assert check.calls == [(None, False)]


async def test_the_sign_in_shows_before_a_slow_quota_and_a_later_view_asks_again(
    monkeypatch,
):
    quota = QuotaCheck()
    quota.gate.clear()
    owner = AgyUI(Check(), quota)
    pushes = recorder(owner)
    await owner_state(owner, Ctx())
    await until(lambda: pushes and quota.calls)
    first = pushes[-1][1]
    assert first["status"]["signed_in"] is True and first["checking"] is False
    assert first["status"]["quota"] is None and first["checking_quota"] is True
    quota.gate.set()
    await until(lambda: pushes[-1][1]["checking_quota"] is False)
    assert pushes[-1][1]["status"]["quota"]["remaining_credits"] == 1

    await owner_state(owner, Ctx())
    assert quota.calls == [(None, False)]
    monkeypatch.setattr("kt_agy.ui.owner.CACHE_SECONDS", -1.0)
    state = await owner_state(owner, Ctx())
    assert state["status"]["quota"]["remaining_credits"] == 2
    assert state["checking_quota"] is False


async def test_refresh_forces_a_new_check():
    check = Check()
    owner = AgyUI(check, QuotaCheck())
    recorder(owner)
    result = await owner_call(owner, "refresh", {}, Ctx())
    assert result["status"]["n"] == 1
    result = await owner_call(owner, "refresh", {}, Ctx())
    assert check.calls == [(None, True), (None, True)]
    assert result["status"]["n"] == 2


async def test_save_defaults_validates_stores_and_rechecks_a_new_path(tmp_path):
    check = Check()
    owner = AgyUI(check, QuotaCheck())
    pushes = recorder(owner)
    result = await owner_call(
        owner,
        "save_defaults",
        {"defaults": {"system_prompt_mode": "replace", "approval_timeout": 30}},
        Ctx(),
    )
    assert result == {
        "ok": True,
        "defaults": {"system_prompt_mode": "replace", "approval_timeout": 30},
    }
    assert load_defaults() == {"system_prompt_mode": "replace", "approval_timeout": 30}
    assert pushes[-1][1]["defaults"] == {
        "system_prompt_mode": "replace",
        "approval_timeout": 30,
    }
    assert check.calls == []

    bad = await owner_call(
        owner, "save_defaults", {"defaults": {"system_prompt_mode": "yolo"}}, Ctx()
    )
    assert bad["ok"] is False and "system_prompt_mode" in bad["message"]
    assert load_defaults() == {"system_prompt_mode": "replace", "approval_timeout": 30}

    # Thought level, mode and sandbox are model variants now, not defaults.
    moved = await owner_call(
        owner, "save_defaults", {"defaults": {"mode": "plan", "sandbox": True}}, Ctx()
    )
    assert moved == {"ok": True, "defaults": {}}

    path = str(tmp_path / "agy")
    await owner_call(owner, "save_defaults", {"defaults": {"agy_path": path}}, Ctx())
    await until(lambda: check.calls)
    assert check.calls == [(path, False)]
    with pytest.raises(OwnerArgumentError):
        await owner_call(owner, "save_defaults", {"defaults": ["x"]}, Ctx())
    with pytest.raises(OwnerArgumentError):
        await owner_call(owner, "bind", {}, Ctx())


async def test_non_admins_cannot_save_and_viewers_get_targeted_pushes():
    owner = AgyUI(Check(), QuotaCheck())
    pushes = recorder(owner)
    user = Ctx(user_id=7, multi_user=True, is_admin=False)
    admin = Ctx(user_id=1, multi_user=True, is_admin=True)
    state = await owner_state(owner, user)
    assert state["can_edit"] is False
    with pytest.raises(OwnerForbiddenError):
        await owner_call(
            owner, "save_defaults", {"defaults": {"approval_timeout": 30}}, user
        )
    assert load_defaults() == {}
    await owner_state(owner, admin)
    pushes.clear()
    await owner_call(
        owner, "save_defaults", {"defaults": {"approval_timeout": 30}}, admin
    )
    targeted = {user_id: data["can_edit"] for _, data, user_id in pushes}
    assert targeted == {None: True, 7: False, 1: True}


async def test_real_check_over_the_fake_agy(fake_agy, monkeypatch):
    monkeypatch.setenv("KT_AGY_BIN", str(fake_agy.binary))
    cache = ProbeCache()
    qcache = QuotaCache()

    async def check(agy_path, *, force=False):
        return await check_status(
            agy_path, force=force, cache=cache, quota_cache=qcache
        )

    async def qcheck(agy_path, *, force=False):
        return await check_quota(agy_path, force=force, cache=qcache)

    owner = AgyUI(check, qcheck)
    pushes = recorder(owner)
    state = await owner_call(owner, "refresh", {}, Ctx())
    assert state["status"]["tier"] == "Fake Tier"
    assert state["status"]["source"] == "KT_AGY_BIN"
    await until(lambda: pushes and pushes[-1][1]["status"]["quota"])
    assert pushes[-1][1]["status"]["quota"]["available"] is True
    fake_agy.quota("credits")
    updated = await owner_call(owner, "refresh_quota", {}, Ctx())
    assert updated["status"]["quota"]["remaining_credits"] == 250
    # Signed out since then: nobody is told the figures of before.
    fake_agy.mode("no-keyring")
    out = await owner_call(owner, "refresh", {}, Ctx())
    assert out["status"]["signed_in"] is False
    assert (await qcheck(None))["signed_in"] is False
    assert fake_agy.received("session/prompt") == []
    assert len(fake_agy.received("session/new")) == 2


async def test_a_new_agy_path_is_checked_after_a_running_check(tmp_path):
    check = Check()
    check.gate.clear()
    owner = AgyUI(check, QuotaCheck())
    pushes = recorder(owner)
    await owner_state(owner, Ctx())
    await until(lambda: check.calls)
    path = str(tmp_path / "agy")
    saving = asyncio.create_task(
        owner_call(owner, "save_defaults", {"defaults": {"agy_path": path}}, Ctx())
    )
    for _ in range(200):
        if load_defaults().get("agy_path") == path:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    assert check.calls == [(None, False)] and not saving.done()
    check.gate.set()
    await saving
    for _ in range(200):
        if pushes and (pushes[-1][1]["status"] or {}).get("n") == 2:
            break
        await asyncio.sleep(0.01)
    assert check.calls == [(None, False), (path, False)]
    assert pushes[-1][1]["status"]["n"] == 2


async def test_aclose_cancels_a_running_check():
    check = Check()
    check.gate.clear()
    owner = AgyUI(check, QuotaCheck())
    recorder(owner)
    await owner_state(owner, Ctx())
    await until(lambda: check.calls)
    await owner.aclose()
    assert owner._status is None
