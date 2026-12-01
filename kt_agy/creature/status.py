"""A read-only snapshot of an ``AgyCreature`` for the dashboard."""

from typing import Any


class AgyStatusMixin:
    """``agy_snapshot()``: agy session, settings, usage and activity."""

    _agy_turn: Any
    _agy_approvals: Any
    _agy_home: Any
    _agy_options: Any
    _agy_client: Any
    _agy_last_usage: dict[str, Any]
    harness_state: Any
    _agy_alive: Any

    def agy_activity(self) -> str:
        """``approval`` / ``steering`` / ``turn`` / ``idle`` / ``stopped``."""
        turn = self._agy_turn
        if turn is not None and not turn.finished:
            approvals = self._agy_approvals
            if approvals is not None and approvals.pending:
                return "approval"
            return "steering" if len(turn.requests) > 1 else "turn"
        return "idle" if self._agy_alive() else "stopped"

    def agy_snapshot(self) -> dict[str, Any]:
        state = self.harness_state()
        client = self._agy_client
        process = getattr(client, "process", None) if client is not None else None
        return {
            "agy_session_id": state.get("session_id"),
            "home": state.get("home"),
            "model": state.get("model"),
            "thought_level": state.get("thought_level"),
            "mode": state.get("mode"),
            "prompt_mode": self._agy_options.system_prompt_mode,
            "activity": self.agy_activity(),
            "pid": getattr(process, "pid", None),
            "usage": dict(self._agy_last_usage),
        }
