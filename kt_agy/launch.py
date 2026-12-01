"""Command lines that run a ``kt_agy`` module in a fresh Python process.

agy starts the MCP bridge and the hook command itself, with the Python that runs
KohakuTerrarium. That Python imports installed KT packages through KT's package
loader, not through its own path, so each command first puts this package's
folder on the import path and then runs the module.
"""

import sys
from pathlib import Path

PACKAGE_ROOT = str(Path(__file__).resolve().parent.parent)


def bootstrap(module: str) -> str:
    """Python source that makes ``kt_agy`` importable and runs ``module`` as ``__main__``."""
    return (
        "import runpy, sys; "
        f"sys.path.insert(0, {PACKAGE_ROOT!r}); "
        f"runpy.run_module({module!r}, run_name='__main__', alter_sys=True)"
    )


def module_argv(
    module: str, args: list[str], python: str | None = None
) -> tuple[str, list[str]]:
    """The command and arguments that run ``module`` with ``args``."""
    return python or sys.executable, ["-c", bootstrap(module), *args]
