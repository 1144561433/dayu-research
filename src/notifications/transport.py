"""Transport facts; task completion and permission belong to the caller."""
from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True)
class TransportResult:
    status: Literal['submitted', 'unknown', 'not_sent']
    reason: Literal['acknowledged', 'timeout', 'response_uncertain', 'spawn_failed',
                    'interface_unavailable', 'transport_exception']
    returncode: int | None = None


class Transport(Protocol):
    name: str

    def send(self, recipient: str, message: str) -> TransportResult:
        """not_sent is allowed ONLY when this attempt could not have submitted."""
        ...
