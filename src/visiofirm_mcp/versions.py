"""Whether this server and the VisioFirm it is connected to belong together.

Any 2.0.x of one works with any 2.0.x of the other. With other numbers most
things still work, so a mismatch is a warning, never a failure.
"""

from __future__ import annotations

import re
import sys
import threading

from visiofirm_mcp import __version__
from visiofirm_mcp.bridge import BridgeError, VisioFirm

RELEASED = re.compile(r"(\d+)\.(\d+)(?:\.\d+)*")
# Before it, the two packages were numbered apart.
FIRST_SHARED = 2


def _line(version: str) -> tuple[int, int] | None:
    """The first two numbers of a released version; None for a development one or a beta."""
    found = RELEASED.fullmatch(version)
    return (int(found[1]), int(found[2])) if found else None


def mismatch(mine: str, server: str) -> str | None:
    """What to install when both are released and their first two numbers differ."""
    ours, theirs = _line(mine), _line(server)
    if ours is None or theirs is None or ours == theirs:
        return None
    fixes = [f'pip install "visiofirm=={ours[0]}.{ours[1]}.*" where VisioFirm runs']
    if theirs[0] >= FIRST_SHARED:
        package = f'"visiofirm-mcp=={theirs[0]}.{theirs[1]}.*"'
        fixes.insert(0, f"pip install {package} here (with uvx: uvx {package})")
    return (
        f"visiofirm-mcp {mine} is connected to VisioFirm {server}: their first two numbers should be the same, "
        f"and some tools may not work. To fix it: {', or '.join(fixes)}."
    )


class VersionCheck:
    """Warns once on stderr, however many clients connect."""

    def __init__(self, mine: str = __version__) -> None:
        self._mine = mine
        self._done = False
        self._checking = threading.Lock()

    def __call__(self, visiofirm: VisioFirm) -> None:
        with self._checking:
            if self._done:
                return
            try:
                found = mismatch(self._mine, visiofirm.version())
            except (BridgeError, ValueError):
                return  # tried again with the next client
            self._done = True
            if found:
                print(f"visiofirm-mcp: warning: {found}", file=sys.stderr, flush=True)
