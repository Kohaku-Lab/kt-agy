"""``kt_agy/ui/api.py``: the dashboard's raw routes over a real engine."""

import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from kohakuterrarium.api.auth.config import AuthConfig
from kohakuterrarium.api.ext import current_engine
from kohakuterrarium.core.config.types import AgentConfig
from kohakuterrarium.terrarium.engine.engine import Terrarium

from kt_agy.creature.home import homes_root, new_home, write_session_marker
from kt_agy.ui.api import router

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake agy is POSIX")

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
    app.dependency_overrides[current_engine] = lambda: engine
    app.state.auth_config = auth or AuthConfig()
    return app


def client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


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
