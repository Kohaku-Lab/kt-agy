"""``kt_agy/ui/api.py``: the dashboard's raw routes over a real engine."""

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from kohakuterrarium.api.auth.config import AuthConfig
from kohakuterrarium.api.ext import EXT_PACKAGE_SCOPE_KEY, current_service, package_node
from kohakuterrarium.api.ext.package_node import PackageNode
from kohakuterrarium.core.config.types import AgentConfig
from kohakuterrarium.errors import NotFoundError
from kohakuterrarium.terrarium.engine.engine import Terrarium
from kohakuterrarium.terrarium.service.service import LocalTerrariumService

from kt_agy.creature import registry
from kt_agy.creature.home import homes_root, new_home, write_session_marker
from kt_agy.ui.api import router

CONFIG = """\
name: agyc
controller:
  llm: agy/gemini-4-hydrogen
  extra_body:
    mode: plan
system_prompt: You are agyc.
input:
  type: none
output:
  type: none
"""


def app_for(engine, auth: AuthConfig | None = None) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_service] = lambda: LocalTerrariumService(engine)
    app.state.auth_config = auth or AuthConfig()
    return app


def client(app: FastAPI) -> httpx.AsyncClient:
    async def served(scope, receive, send):
        await app({**scope, EXT_PACKAGE_SCOPE_KEY: "kt-agy"}, receive, send)

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=served), base_url="http://test"
    )


class OtherProcess:
    """A node in another process, which answers with a list or fails."""

    def __init__(self, answer):
        self.answer = answer

    def connected_nodes(self):
        return ()

    async def node_call(self, name, args, *, node):
        assert args["function"] == "homes_in_use"
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class OpenCreature:
    """What the registry reads of an open creature whose agy does not run."""

    def __init__(self, home):
        self._agy_home = home


@pytest.mark.parametrize(
    "others, status",
    [
        ([[]], 200),
        ([[], []], 200),
        ([["this home"]], 409),
        ([[], ["this home"]], 409),
        ([[], ConnectionError("the node is starting")], 503),
        ([NotFoundError("an older kt-agy without this function")], 503),
        ([None], 503),
    ],
)
async def test_a_home_goes_only_when_every_node_says_it_is_free(
    others, status, isolated_config
):
    home = new_home("idle")
    home.kt_dir.mkdir(parents=True)
    nodes = [
        OtherProcess([str(home.root)] if one == ["this home"] else one)
        for one in others
    ]
    app = app_for(None)
    app.dependency_overrides[package_node] = lambda: PackageNode(
        "kt-agy", nodes[0], lambda: nodes
    )
    async with client(app) as http:
        gone = await http.delete(f"/homes/{home.root.name}")
        assert gone.status_code == status, gone.text
        assert home.root.exists() is (status != 200)
        listed = await http.get("/homes")
        assert listed.status_code == (503 if status == 503 else 200)


async def test_an_open_creature_keeps_its_home_while_agy_does_not_run(
    kt_agy_installed,
):
    home = new_home("idle")
    home.kt_dir.mkdir(parents=True)
    creature = OpenCreature(home)
    registry.track(creature)
    async with Terrarium() as engine:
        async with client(app_for(engine)) as http:
            url = f"/homes/{home.root.name}"
            assert (await http.delete(url)).status_code == 409
            assert home.root.exists()
            registry.untrack(creature)
            assert (await http.delete(url)).status_code == 200
            assert not home.root.exists()


async def test_creatures_homes_and_guarded_removal(
    kt_agy_installed, agy_on_path, tmp_path
):
    folder = tmp_path / "creatures" / "agyc"
    folder.mkdir(parents=True)
    (folder / "config.yaml").write_text(CONFIG, encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    orphan = new_home("old").prepare()
    write_session_marker(orphan, str(tmp_path / "deleted.kohakutr"), "old")
    (orphan.root / "conv.bin").write_bytes(b"0" * 3000)

    async with Terrarium(pwd=str(workspace), session_dir=str(sessions)) as engine:
        plain = await engine.add_creature(
            AgentConfig(name="plain", system_prompt="hi", llm_profile="kt/none")
        )
        creature = await engine.add_creature(str(folder))
        await creature.agent.run("echo hi")
        async with client(app_for(engine)) as http:
            rows = (await http.get("/creatures")).json()["creatures"]
            [row] = rows
            assert row["creature_id"] == creature.creature_id != plain.creature_id
            assert row["name"] == "agyc" and row["graph_id"] == creature.graph_id
            assert row["status"] in ("idle", "busy")
            assert row["agy_session_id"] == "s-1"
            assert row["model"] == "gemini-4-hydrogen" and row["mode"] == "plan"
            assert row["activity"] == "idle"
            assert row["usage"]["context_size"] > 0
            assert row["session_file"] and Path(row["session_file"]).exists()
            live_name = Path(row["home"]).name

            quota = (await http.get("/quota?refresh=true")).json()
            assert quota["available"] is True
            assert [g["name"] for g in quota["groups"]] == [
                "Gemini Models",
                "Claude and GPT models",
            ]

            homes = (await http.get("/homes")).json()
            assert homes["root"] == str(homes_root())
            by_name = {h["name"]: h for h in homes["homes"]}
            assert by_name[live_name]["in_use"] is True
            assert by_name[live_name]["session"] == "present"
            assert by_name[orphan.root.name]["session"] == "missing"
            assert by_name[orphan.root.name]["size"] >= 3000
            assert by_name[orphan.root.name]["in_use"] is False

            busy = await http.delete(f"/homes/{live_name}")
            assert busy.status_code == 409
            assert busy.json()["detail"]["error"] == "home_in_use"
            assert Path(row["home"]).is_dir()
            missing = await http.delete("/homes/nope")
            assert missing.status_code == 404
            assert (await http.delete("/homes/..")).status_code == 404
            gone = await http.delete(f"/homes/{orphan.root.name}")
            assert gone.json() == {"ok": True, "name": orphan.root.name}
            assert not orphan.root.exists()

        locked = app_for(engine, AuthConfig(admin_token="s3cret"))
        async with client(locked) as http:
            assert (await http.get("/creatures")).status_code == 200
            assert (await http.get("/homes")).status_code == 401
            assert (await http.delete(f"/homes/{live_name}")).status_code == 401
            ok = await http.get("/homes", headers={"x-admin-token": "s3cret"})
            assert [h["name"] for h in ok.json()["homes"]] == [live_name]
        await engine.remove_creature(creature.creature_id)
        async with client(app_for(engine)) as http:
            assert (await http.get("/creatures")).json() == {"creatures": []}
            homes = (await http.get("/homes")).json()["homes"]
            assert [(h["name"], h["in_use"]) for h in homes] == [(live_name, False)]
