"""Model, thought level and mode of an ``AgyCreature``'s agy session.

agy resets these to its defaults on every ``session/new``, ``session/load``
and ``session/resume``, so they are applied after each open. An explicitly
configured value (creature config or the selected model variant) agy does
not offer is an error; a value taken from the profile's ``reasoning_effort``
or a saved state is skipped when not offered.
agy may silently lower a thought level, so the value is read back.
"""

import asyncio
from typing import Any

from kohakuterrarium.utils.logging import get_logger

from kt_agy.acp.session import AcpSession
from kt_agy.creature.defaults import load_defaults
from kt_agy.creature.options import AgyOptionError, option_choices, parse_options
from kt_agy.errors import AcpRpcError

logger = get_logger(__name__)

VARIANT_KEYS = ("thought_level", "mode", "sandbox")


class AgyModelMixin:
    """``set_model`` and the config options applied to each agy session."""

    config: Any
    llm: Any
    llm_profile: Any
    _agy_options: Any
    _agy_saved_config: dict[str, str]
    _agy_session: AcpSession | None
    _agy_lock: Any

    def _agy_wanted(self) -> list[tuple[str, str, bool]]:
        """``(config id, value, strict)`` to apply, in order."""
        wanted: list[tuple[str, str, bool]] = []
        model = getattr(self.llm, "model", "")
        if model:
            wanted.append(("model", model, True))
        options = self._agy_options
        effort = getattr(self.llm_profile, "reasoning_effort", None)
        if options.thought_level:
            wanted.append(("thought_level", options.thought_level, True))
        elif isinstance(effort, str) and effort:
            wanted.append(("thought_level", effort, False))
        elif self._agy_saved_config.get("thought_level"):
            wanted.append(
                ("thought_level", self._agy_saved_config["thought_level"], False)
            )
        if options.mode:
            wanted.append(("mode", options.mode, True))
        elif self._agy_saved_config.get("mode"):
            wanted.append(("mode", self._agy_saved_config["mode"], False))
        return wanted

    async def _agy_switch_options(self, extra_body: dict[str, Any] | None) -> Any:
        """Options after a model switch: the new profile's ``extra_body``.

        The creature's own non-variant keys (prompt mode, folders, ...) and
        the package defaults still apply; the variant keys come from the
        switch.
        """
        own = {
            key: value
            for key, value in (getattr(self.config, "extra_body", None) or {}).items()
            if key not in VARIANT_KEYS
        }
        defaults = await asyncio.to_thread(load_defaults)
        return parse_options({**(extra_body or {}), **own}, defaults)

    async def _agy_apply_config(self, session: AcpSession) -> None:
        """Set model, thought level and mode on ``session``.

        Raises:
            AgyOptionError: An explicit value is not offered or agy refused it.
        """
        wanted = self._agy_wanted()
        for config_id, value, strict in wanted:
            choices = option_choices(session.option(config_id))
            if strict and session.option(config_id) and value not in choices:
                raise AgyOptionError(
                    f"agy offers no {config_id} {value!r}; choose one of {choices}"
                )
        for config_id, value, strict in wanted:
            option = session.option(config_id)
            if option is None:
                logger.debug("agy offers no such option", option_id=config_id)
                continue
            if value not in option_choices(option):
                logger.debug(
                    "Skipped an agy option value agy does not offer",
                    option_id=config_id,
                    value=value,
                )
                continue
            if option.get("currentValue") == value:
                continue
            try:
                await session.set_config_option(config_id, value)
            except AcpRpcError as exc:
                raise AgyOptionError(
                    f"agy refused {config_id}={value!r}: {exc.rpc_message}"
                ) from exc
            actual = session.option_value(config_id)
            if actual != value:
                logger.warning(
                    "agy applied a different value than requested",
                    creature=self.config.name,
                    option_id=config_id,
                    requested=value,
                    applied=str(actual),
                )

    async def set_model(self, model: str, options: dict[str, Any]) -> None:
        """Switch the agy session to ``model`` with the new profile's options.

        Called between turns (a model or variant switch). Model, thought
        level and mode apply now. A changed launch option (sandbox, skip_permissions,
        agy path, prompt mode, folders) restarts agy when the next turn starts, which
        resumes the same agy session.

        Raises:
            AgyOptionError: The model or an option is not offered by agy.
        """
        previous = self._agy_options
        self._agy_options = await self._agy_switch_options(options.get("extra_body"))
        try:
            async with self._agy_lock:
                session = self._agy_session
                if session is None:
                    return
                if model not in option_choices(session.option("model")):
                    raise AgyOptionError(f"agy offers no model {model!r}")
                await self._agy_apply_config(session)
        except BaseException:
            self._agy_options = previous
            raise
