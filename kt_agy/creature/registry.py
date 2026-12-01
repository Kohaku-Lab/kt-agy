"""The ``AgyCreature`` instances open in this process, across every engine.

A creature is tracked from ``open_harness`` to ``close_harness``. The
dashboard uses it to refuse removing the home of a creature still open here.
"""

import weakref
from pathlib import Path
from typing import Any

_LIVE: "weakref.WeakSet[Any]" = weakref.WeakSet()


def track(creature: Any) -> None:
    _LIVE.add(creature)


def untrack(creature: Any) -> None:
    _LIVE.discard(creature)


def live_creatures() -> list[Any]:
    return list(_LIVE)


def live_home_roots() -> set[Path]:
    """Resolved home folders of the tracked creatures."""
    roots = set()
    for creature in live_creatures():
        home = getattr(creature, "_agy_home", None)
        if home is not None:
            roots.add(Path(home.root).resolve())
    return roots
