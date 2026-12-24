"""Whether this process serves the public demo, where visitors may look but not change
anything that lasts. The entry point decides once and passes the answer on."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

DEMO_MODE_ENV = "YAFFO_DEMO_MODE"


class DemoModeOperationBlocked(RuntimeError):
    pass


@dataclass(frozen=True)
class RunMode:
    demo: bool

    def reject(self, operation: str) -> None:
        """Refuse `operation` in the demo. Routes block it first; this is the backstop in the
        code that would do it."""
        if self.demo:
            raise DemoModeOperationBlocked(f"{operation} is disabled in demo mode")


def demo_requested(environ: Mapping[str, str]) -> bool:
    return environ.get(DEMO_MODE_ENV) == "1"
