"""Raw routes of the "agy creatures" dashboard, served under ``/api/ext/kt-agy/``.

The creatures may run in another process, so what they do is asked through
``ui.node`` (``kt_agy/ui/node.py``). Saved homes are host-wide files: listing and
removing them needs the admin rule, and asks the creatures of every account.
"""

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from kohakuterrarium.api.ext import require_admin

from kt_agy.creature.defaults import load_defaults
from kt_agy.creature.home import (
    HomeError,
    HomeInUseError,
    homes_root,
    list_homes,
    remove_saved_home,
)
from kt_agy.kt.node import package_node
from kt_agy.ui.status import check_quota

router = APIRouter()


async def homes_in_use(node=Depends(package_node)) -> set[Path]:
    """The homes of all running agy creatures; 503 unless every node has said so."""
    try:
        answers = await node.call_all("homes_in_use")
        if not answers:
            raise RuntimeError("nobody answered")
        return {Path(home).resolve() for homes in answers for home in homes}
    except Exception as exc:
        message = f"KT cannot tell which homes creatures use now, so all stay: {exc}"
        raise HTTPException(
            status_code=503, detail={"error": "use_unknown", "message": message}
        ) from exc


@router.get("/creatures")
async def creatures(node=Depends(package_node)) -> dict:
    return {"creatures": await node.call("creatures")}


@router.get("/quota")
async def quota(refresh: bool = False) -> dict:
    defaults = await asyncio.to_thread(load_defaults)
    return await check_quota(defaults.get("agy_path"), force=refresh)


@router.get("/homes", dependencies=[Depends(require_admin)])
async def homes(in_use: set[Path] = Depends(homes_in_use)) -> dict:
    rows = await asyncio.to_thread(list_homes, in_use)
    return {"root": str(homes_root()), "homes": rows}


@router.delete("/homes/{name}", dependencies=[Depends(require_admin)])
async def remove_home(name: str, in_use: set[Path] = Depends(homes_in_use)) -> dict:
    try:
        await asyncio.to_thread(remove_saved_home, name, in_use)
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
