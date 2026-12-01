"""``AgyCreature``: a KT creature whose reasoning loop is the user's own agy.

agy runs its own agent loop over ACP; KT offers it tools, sub-agents,
policy, approvals and output sinks through ``self.host``. The parts are
mixins, one concern each (see ``README.md`` in this folder).
"""

from typing import Any, ClassVar

from kohakuterrarium.core.config.load import AgentConfig
from kohakuterrarium.external.assembly import ExternalCreature

from kt_agy.creature.harness import AgyHarnessMixin
from kt_agy.creature.model import AgyModelMixin
from kt_agy.creature.status import AgyStatusMixin
from kt_agy.creature.turn import AgyTurnMixin


class AgyCreature(
    AgyStatusMixin, AgyTurnMixin, AgyHarnessMixin, AgyModelMixin, ExternalCreature
):
    """External creature driven by ``agy acp``."""

    interfaces: ClassVar[frozenset[str]] = frozenset(
        {
            "converse",
            "system_prompt",
            "tools",
            "subagents",
            "triggers",
            "steer",
            "plugin_hooks",
            "approvals",
            "interrupt",
            "resume",
            "model",
            "usage",
            "activity",
            "thoughts",
            "images",
        }
    )

    def __init__(self, config: AgentConfig, **kwargs: Any) -> None:
        self._init_agy_harness_state()
        self._init_agy_turn_state()
        super().__init__(config, **kwargs)
