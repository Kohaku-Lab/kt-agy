"""Package-wide UI owner behind Settings → "Antigravity (agy)".

One instance per host process (``ui.handler``). It reports agy's status
(binary, version, sign-in, tier, models), keeping the last check until the
user refreshes, and reads / saves the default options of agy creatures.
It never signs in and never sends a prompt.
"""

import asyncio
import time
from typing import Any

from kohakuterrarium.modules.ui_owner import (
    OwnerArgumentError,
    OwnerForbiddenError,
    UIOwnerMixin,
)
from kohakuterrarium.utils.logging import get_logger

from kt_agy.creature.defaults import defaults_file, load_defaults, save_defaults
from kt_agy.creature.options import AGY_MODES, PROMPT_MODES, AgyOptionError
from kt_agy.errors import SIGN_IN_COMMAND
from kt_agy.quota import CACHE_SECONDS
from kt_agy.ui.status import check_quota, check_status, empty_quota

logger = get_logger(__name__)

MAX_VIEWERS = 64
KEPT_WITHIN = 0.1


def can_edit(context: Any) -> bool:
    """Admins (and every caller of a host without an admin rule) may save."""
    return context is None or bool(getattr(context, "is_admin", True))


class AgyUI(UIOwnerMixin):
    """agy status, quota, models and creature defaults."""

    def __init__(self, check=check_status, quota_check=check_quota):
        self._check = check
        self._quota_check = quota_check
        self._status: dict[str, Any] | None = None
        self._task: asyncio.Task | None = None
        self._quota_task: asyncio.Task | None = None
        self._quota_at = 0.0
        self._viewers: dict[int, Any] = {}

    # ── state ──────────────────────────────────────────────────────

    async def ui_state(self, context: Any = None) -> dict:
        """Status, defaults and choices; the first view starts a check.

        A later view asks for the quota again, which changes with every turn.
        """
        self._note_viewer(context)
        if self._status is None:
            self._start_check(force=False)
        elif self._status.get("signed_in") and self._quota_is_old():
            check = self._start_quota_check(force=False)
            # Figures that are kept come at once, without a view of the waiting.
            await asyncio.wait({check}, timeout=KEPT_WITHIN)
        return await self._state(context)

    async def _state(self, context: Any) -> dict:
        defaults = await asyncio.to_thread(load_defaults)
        return {
            "status": self._status,
            "checking": self._task is not None and not self._task.done(),
            "checking_quota": (
                self._quota_task is not None and not self._quota_task.done()
            ),
            "defaults": defaults,
            "defaults_file": str(defaults_file()),
            "choices": {"mode": list(AGY_MODES), "prompt_mode": list(PROMPT_MODES)},
            "can_edit": can_edit(context),
        }

    def _note_viewer(self, context: Any) -> None:
        user_id = getattr(context, "user_id", None)
        if not getattr(context, "multi_user", False) or user_id is None:
            return
        self._viewers.pop(user_id, None)
        self._viewers[user_id] = context
        while len(self._viewers) > MAX_VIEWERS:
            self._viewers.pop(next(iter(self._viewers)))

    async def _push(self) -> None:
        """One untargeted push, plus one per signed-in viewer under multi-user."""
        self.ui_emit("state", await self._state(None))
        for user_id, context in list(self._viewers.items()):
            self.ui_emit("state", await self._state(context), user_id=user_id)

    # ── status check ───────────────────────────────────────────────

    def _start_check(self, *, force: bool) -> asyncio.Task:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_check(force))
        return self._task

    async def _run_check(self, force: bool) -> None:
        try:
            status = await self._check(await self._agy_path(), force=force)
            self._status = {**status, "quota": self._known_quota(status)}
        except Exception as exc:
            logger.warning("agy status check failed", error=str(exc))
            self._status = {"found": False, "quota": None, "error": str(exc)}
        finally:
            self._task = None if self._task is asyncio.current_task() else self._task
        if self._status.get("signed_in"):
            self._start_quota_check(force=force)
        await self._push()

    def _known_quota(self, status: dict[str, Any]) -> dict[str, Any] | None:
        """What a new status can say of the quota before agy is asked for it."""
        if status.get("signed_in") is False:
            command = status.get("login_command") or SIGN_IN_COMMAND
            return empty_quota(signed_in=False, login_command=command)
        before = self._status or {}
        same = before.get("binary") == status.get("binary")
        return before.get("quota") if same and status.get("signed_in") else None

    def _quota_is_old(self) -> bool:
        return time.monotonic() - self._quota_at > CACHE_SECONDS

    async def _agy_path(self) -> str | None:
        return (await asyncio.to_thread(load_defaults)).get("agy_path")

    def _start_quota_check(self, *, force: bool) -> asyncio.Task:
        if self._quota_task is None or self._quota_task.done():
            self._quota_task = asyncio.create_task(self._run_quota_check(force))
        return self._quota_task

    async def _run_quota_check(self, force: bool) -> None:
        try:
            quota, asked = None, object()
            # The path may have been changed while agy was asked.
            while (path := await self._agy_path()) != asked:
                quota, asked = await self._quota_check(path, force=force), path
            if isinstance(self._status, dict):
                self._status = {**self._status, "quota": quota}
        except Exception as exc:
            logger.warning("agy quota check failed", error=str(exc))
        finally:
            self._quota_at = time.monotonic()
            if self._quota_task is asyncio.current_task():
                self._quota_task = None
        await self._push()

    # ── actions ────────────────────────────────────────────────────

    async def ui_call(self, action: str, args: dict, context: Any = None) -> Any:
        """``refresh`` / ``refresh_quota`` re-check agy; ``save_defaults`` stores defaults."""
        self._note_viewer(context)
        match action:
            case "refresh":
                await asyncio.shield(self._start_check(force=True))
                return await self._state(context)
            case "refresh_quota":
                if self._status is None:
                    await asyncio.shield(self._start_check(force=True))
                else:
                    await asyncio.shield(self._start_quota_check(force=True))
                return await self._state(context)
            case "save_defaults":
                return await self.save(args, context)
        raise OwnerArgumentError(f"unknown action {action!r}")

    async def save(self, args: dict, context: Any = None) -> dict:
        if not can_edit(context):
            raise OwnerForbiddenError("only an admin can change agy defaults")
        values = args.get("defaults")
        if not isinstance(values, dict):
            raise OwnerArgumentError("defaults must be an object")
        before = await asyncio.to_thread(load_defaults)
        try:
            saved = await asyncio.to_thread(save_defaults, values)
        except AgyOptionError as exc:
            return {"ok": False, "message": str(exc)}
        if saved.get("agy_path") != before.get("agy_path"):
            running = self._task
            if running is not None and not running.done():
                await asyncio.shield(running)
            self._start_check(force=False)
        await self._push()
        return {"ok": True, "defaults": saved}

    async def aclose(self) -> None:
        """Cancel running checks when the handler is replaced or unloaded."""
        tasks = [self._task, self._quota_task]
        self._task = self._quota_task = None
        for task in tasks:
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
