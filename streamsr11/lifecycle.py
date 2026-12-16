"""Connection state for the connection engine.

Each new TCP session gets its own generation number, so results from an older
connection can be told apart.
"""
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class ConnectionPhase(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    IDENTIFIED = "identified"
    BACKOFF = "backoff"
    FAILED = "failed"
    ATTACHED = "attached"  # reserved for a future approved observation mode


class CloseReason(str, Enum):
    CLIENT_REQUEST = "client_request"
    PEER_FIN = "peer_fin"
    PEER_RST = "peer_rst"
    REFUSED = "refused"
    CONNECT_TIMEOUT = "connect_timeout"
    REQUEST_TIMEOUT = "request_timeout"
    EOF = "eof"
    TRANSPORT_ERROR = "transport_error"
    PROTOCOL_ERROR = "protocol_error"
    IDENTITY_MISMATCH = "identity_mismatch"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ConnectionState:
    """Immutable snapshot of the controller connection."""

    phase: ConnectionPhase = ConnectionPhase.DISCONNECTED
    generation: int = 0
    attempt: int = 0
    endpoint: Optional[str] = None
    identity: Optional[str] = None
    opened_at: Optional[float] = None
    last_activity_at: Optional[float] = None
    closed_at: Optional[float] = None
    close_reason: Optional[CloseReason] = None
    next_retry_at: Optional[float] = None
    backoff_seconds: Optional[float] = None

    @property
    def connected(self) -> bool:
        return self.phase in (ConnectionPhase.IDENTIFIED, ConnectionPhase.ATTACHED)

    def is_current_generation(self, generation: int) -> bool:
        return self.connected and generation == self.generation
