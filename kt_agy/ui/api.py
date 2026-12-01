"""Raw routes of the "agy creatures" dashboard, served under ``/api/ext/kt-agy/``.

The running-creature list needs the caller's own engine (per user under
multi-user mode), which the owner RPC does not give a package owner, so the
dashboard uses these routes. Saved homes are host-wide files: listing and
removing them needs the admin rule.
"""

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from kohakuterrarium.api.ext import current_engine, require_admin

from kt_agy.creature import AgyCreature
from kt_agy.creature.home import (
    HomeError,
    HomeInUseError,
    homes_root,
    list_homes,
    remove_saved_home,
)
from kt_agy.creature.registry import live_home_roots

router = APIRouter()


def creature_row(creature: Any) -> dict[str, Any]:
    """One running ``AgyCreature`` of the engine, for the dashboard."""
    agent = creature.agent
    store = getattr(agent, "session_store", None)
    path = getattr(store, "path", None) if store is not None else None
    return {
        "creature_id": creature.creature_id,
        "name": creature.name,
        "graph_id": creature.graph_id,
        "status": creature.status,
        "session_file": str(path) if path else None,
        "session_name": Path(path).stem if path else None,
        **agent.agy_snapshot(),
    }


@router.get("/creatures")
async def creatures(engine=Depends(current_engine)) -> dict:
    rows = [
        creature_row(creature)
        for creature in engine.list_creatures()
        if isinstance(creature.agent, AgyCreature)
    ]
    return {"creatures": rows}


@router.get("/homes", dependencies=[Depends(require_admin)])
async def homes() -> dict:
    rows = await asyncio.to_thread(list_homes, live_home_roots())
    return {"root": str(homes_root()), "homes": rows}


@router.delete("/homes/{name}", dependencies=[Depends(require_admin)])
async def remove_home(name: str) -> dict:
    try:
        await asyncio.to_thread(remove_saved_home, name, live_home_roots())
    except HomeInUseError as exc:
        raise HTTPException(
            status_code=409, detail={"error": "home_in_use", "message": str(exc)}
        ) from exc
    except HomeError as exc:
        raise HTTPException(
            status_code=404, detail={"error": "home_not_found", "message": str(exc)}
        ) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail={"error": "remove_failed", "message": str(exc)}
        ) from exc
    return {"ok": True, "name": name}
