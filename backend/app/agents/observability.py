from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event


class ResearchCancelled(Exception):
    """Stops a disconnected run at the next available checkpoint."""


@dataclass(frozen=True)
class RunControl:
    publish: Callable[[dict], None]
    cancelled: Event = field(default_factory=Event)

    def checkpoint(self) -> None:
        if self.cancelled.is_set():
            raise ResearchCancelled()
