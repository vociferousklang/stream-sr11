"""Service-level command intent and write-uncertainty ledger.

The ledger sits above ``LocalSession``.  Its in-memory protection is
independent of a socket, so reconnecting or constructing a new session cannot
silently clear an uncertain playback write.

**Persistence guarantees:**

* In-memory: protects this process while it is running.
* Export/restore: survives a restart only if the caller durably stores and
  reloads the exported state.  It is not automatic.
* Durable crash safety: the local JSON backend records a staged, revisioned
  transmission before the transport send and requires a startup barrier.

The client guarantee is **at most one attempted playback write per user
intent**, not exactly-once device execution.  There is no transaction ID in the
observed protocol, so an unconfirmed write remains blocking until an explicit,
documented reconciliation decision is recorded.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from enum import Enum
import time
from typing import Callable, Dict, List, Optional
import uuid


class CommandKind(str, Enum):
    PLAYBACK_WRITE = "playback_write"
    READ_ONLY = "read_only"


class IntentState(str, Enum):
    CREATED = "created"
    REJECTED_BEFORE_SEND = "rejected_before_send"
    TRANSMISSION_POSSIBLE = "transmission_possible"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    CONFIRMED = "confirmed"
    UNCERTAIN = "uncertain"
    RECONCILED = "reconciled"


_BLOCKING_STATES = frozenset({
    IntentState.TRANSMISSION_POSSIBLE,
    IntentState.AWAITING_CONFIRMATION,
    IntentState.UNCERTAIN,
})


class ReconciliationDecision(str, Enum):
    EFFECT_OBSERVED = "effect_observed"
    NO_EFFECT_OBSERVED = "no_effect_observed"
    ABANDONED = "abandoned"


@dataclass(frozen=True)
class CommandIntent:
    intent_id: str
    kind: CommandKind
    state: IntentState
    description: str
    created_at: Optional[float]
    created_wall: Optional[float]
    request_id: Optional[str] = None
    attempted_at: Optional[float] = None
    attempted_wall: Optional[float] = None
    sent_at: Optional[float] = None
    sent_wall: Optional[float] = None
    generation: Optional[int] = None
    failure_reason: Optional[str] = None
    attempt_count: int = 0
    durable: Optional[bool] = None
    reconciled_at: Optional[float] = None
    reconciled_wall: Optional[float] = None
    reconciliation: Optional[ReconciliationDecision] = None
    reconciliation_note: Optional[str] = None


@dataclass(frozen=True)
class TransmissionRecord:
    """Durable pre-send record; must be committed before the transport send."""

    intent_id: str
    kind: CommandKind
    description: str
    generation: int
    recorded_wall: float
    request_id: Optional[str] = None
    attempt_count: int = 1


class UncertaintyPersistenceError(RuntimeError):
    """A durable uncertainty record could not be committed before send."""


class UncertaintyPersistence(ABC):
    """Synchronous persistence boundary for durable services.

    ``requires_durable_outcome`` distinguishes a real durable backend from the
    in-memory/null implementation. Only a durable backend should require the
    confirmed/reconciled intent to be committed before the ledger unblocks.

    ``record_before_transmission`` must atomically commit a durable record and
    return only when the record is safe.  If it raises, the coordinator must not
    send the playback command.  ``record_outcome`` is an audit update; failure
    must be reported but cannot turn a confirmed device outcome into a replay.
    """

    requires_durable_outcome = False

    @abstractmethod
    def record_before_transmission(self, record: TransmissionRecord, *,
                                   expected_revision: Optional[int] = None) -> None:
        raise NotImplementedError

    @abstractmethod
    def record_outcome(self, intent: CommandIntent, *,
                       expected_revision: Optional[int] = None) -> None:
        raise NotImplementedError


class NullUncertaintyPersistence(UncertaintyPersistence):
    """No durable backend; in-memory uncertainty protection only."""

    def record_before_transmission(self, record: TransmissionRecord, *,
                                   expected_revision: Optional[int] = None) -> None:
        return None

    def record_outcome(self, intent: CommandIntent, *,
                       expected_revision: Optional[int] = None) -> None:
        return None


class CommandUncertaintyLedger:
    """Tracks intents and blocks new writes while any outcome is uncertain."""

    SCHEMA_VERSION = 2
    _SUPPORTED_SCHEMA_VERSIONS = (1, 2)

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time,
                 id_factory: Optional[Callable[[], str]] = None):
        self._clock = clock
        self._wall_clock = wall_clock
        self._id_factory = id_factory or (lambda: uuid.uuid4().hex)
        self._intents: Dict[str, CommandIntent] = {}
        self._order: List[str] = []
        self._connection_generation = 0

    def _intent(self, intent_id: str) -> CommandIntent:
        try:
            return self._intents[intent_id]
        except KeyError as exc:
            raise KeyError(f'Unknown command intent: {intent_id}') from exc

    def get_intent(self, intent_id: str) -> CommandIntent:
        return self._intent(intent_id)

    def create_intent(self, kind: CommandKind, description: str, *,
                      now: Optional[float] = None,
                      intent_id: Optional[str] = None,
                      request_id: Optional[str] = None) -> str:
        if not isinstance(kind, CommandKind):
            raise ValueError('Command kind must be a CommandKind')
        if not isinstance(description, str) or not description:
            raise ValueError('A command description is required')
        if request_id is not None and (
                not isinstance(request_id, str) or not request_id):
            raise ValueError('request_id must be a nonempty string')
        if request_id is not None and any(
                i.request_id == request_id for i in self._intents.values()):
            raise ValueError('Duplicate request_id')
        t = self._clock() if now is None else now
        if intent_id is None:
            intent_id = self._id_factory()
        if (not isinstance(intent_id, str) or not intent_id
                or intent_id in self._intents):
            raise ValueError('Intent ID is invalid or duplicate')
        self._intents[intent_id] = CommandIntent(
            intent_id=intent_id, kind=kind, state=IntentState.CREATED,
            description=description, created_at=t, created_wall=self._wall_clock(),
            request_id=request_id,
        )
        self._order.append(intent_id)
        return intent_id

    def mark_rejected_before_send(self, intent_id: str, reason: str, *,
                                  now: Optional[float] = None):
        """Record a command rejected before a send was attempted."""
        intent = self._intent(intent_id)
        if intent.state != IntentState.CREATED:
            raise ValueError('Only a newly created intent can be rejected before send')
        if not isinstance(reason, str) or not reason:
            raise ValueError('A rejection reason is required')
        t = self._clock() if now is None else now
        self._intents[intent_id] = replace(
            intent, state=IntentState.REJECTED_BEFORE_SEND,
            failure_reason=reason, reconciled_at=t,
            reconciled_wall=self._wall_clock(),
        )
        return self._intents[intent_id]

    def mark_attempted(self, intent_id: str, *, generation: Optional[int] = None,
                       now: Optional[float] = None):
        """Record entry into the actual transport-write boundary.

        The caller must invoke this synchronously at the boundary, after durable
        persistence has succeeded and immediately before the transport send.
        """
        intent = self._intent(intent_id)
        if intent.state != IntentState.CREATED or intent.attempt_count:
            raise ValueError('An intent can attempt exactly one playback write attempt')
        t = self._clock() if now is None else now
        self._intents[intent_id] = replace(
            intent, state=IntentState.TRANSMISSION_POSSIBLE,
            attempted_at=t, attempted_wall=self._wall_clock(),
            attempt_count=1, generation=generation,
        )
        return self._intents[intent_id]

    def mark_sent(self, intent_id: str, *, now: Optional[float] = None):
        """Record that the transport send call returned; confirmation is pending."""
        intent = self._intent(intent_id)
        if intent.state != IntentState.TRANSMISSION_POSSIBLE:
            raise ValueError('Only a transmission-possible intent can be marked sent')
        t = self._clock() if now is None else now
        self._intents[intent_id] = replace(
            intent, state=IntentState.AWAITING_CONFIRMATION,
            sent_at=t, sent_wall=self._wall_clock(),
        )
        return self._intents[intent_id]

    def mark_confirmed(self, intent_id: str, *, now: Optional[float] = None):
        intent = self._intent(intent_id)
        if intent.state not in (IntentState.TRANSMISSION_POSSIBLE,
                                IntentState.AWAITING_CONFIRMATION):
            raise ValueError('Only a transmitted intent can be confirmed')
        t = self._clock() if now is None else now
        self._intents[intent_id] = replace(
            intent, state=IntentState.CONFIRMED, durable=False,
            reconciled_at=t, reconciled_wall=self._wall_clock(),
        )
        return self._intents[intent_id]

    def mark_uncertain(self, intent_id: str, reason: str, *,
                       now: Optional[float] = None):
        """Keep uncertainty after a closure, timeout, cancellation or exception."""
        intent = self._intent(intent_id)
        if intent.state not in _BLOCKING_STATES:
            raise ValueError('Only a possibly transmitted intent can be uncertain')
        if not isinstance(reason, str) or not reason:
            raise ValueError('An uncertainty reason is required')
        self._intents[intent_id] = replace(
            intent, state=IntentState.UNCERTAIN, failure_reason=reason,
        )
        return self._intents[intent_id]

    def mark_durable(self, intent_id: str):
        """Record that the current resolved state is durably stored."""
        intent = self._intent(intent_id)
        if intent.state not in (IntentState.CONFIRMED, IntentState.RECONCILED):
            raise ValueError('Only a resolved intent can be marked durable')
        self._intents[intent_id] = replace(intent, durable=True)
        return self._intents[intent_id]

    def mark_not_required(self, intent_id: str):
        """Record that the configured backend is intentionally memory-only."""
        intent = self._intent(intent_id)
        if intent.state not in (IntentState.CONFIRMED, IntentState.RECONCILED):
            raise ValueError('Only a resolved intent can be marked non-durable')
        self._intents[intent_id] = replace(intent, durable=None)
        return self._intents[intent_id]

    def mark_commit_pending(self, intent_id: str):
        """Force a resolved intent back to durability-pending.

        Used only when a journal's pending-commit marker proves that the
        original outcome write was not fully committed.
        """
        intent = self._intent(intent_id)
        if intent.state in (IntentState.CONFIRMED, IntentState.RECONCILED):
            self._intents[intent_id] = replace(intent, durable=False)
        elif intent.state not in _BLOCKING_STATES:
            raise ValueError('A commit marker requires a resolved or blocking intent')
        return self._intents[intent_id]

    def note_connection_replaced(self, generation: int, *,
                                 now: Optional[float] = None):
        """Record a reconnect without changing any intent state."""
        if type(generation) is not int or generation < 0:
            raise ValueError('Connection generation must be a non-negative integer')
        self._connection_generation = generation
        return generation

    @property
    def connection_generation(self) -> int:
        return self._connection_generation

    def blocking_intents(self) -> tuple:
        blocking = []
        for intent_id in self._order:
            intent = self._intents[intent_id]
            if intent.kind != CommandKind.PLAYBACK_WRITE:
                continue
            if intent.state in _BLOCKING_STATES:
                blocking.append(intent)
            elif intent.state in (IntentState.CONFIRMED, IntentState.RECONCILED):
                if intent.durable is False:
                    blocking.append(intent)
        return tuple(blocking)

    def has_blocking_uncertainty(self) -> bool:
        return bool(self.blocking_intents())

    def may_attempt(self, kind: CommandKind) -> bool:
        """Read-only synchronisation is allowed; new writes are not."""
        if not isinstance(kind, CommandKind):
            raise ValueError('Command kind must be a CommandKind')
        if kind == CommandKind.READ_ONLY:
            return True
        return not self.has_blocking_uncertainty()

    def reconcile(self, intent_id: str, decision: ReconciliationDecision, *,
                  note: str, now: Optional[float] = None):
        """Explicitly clear one uncertain write after operator reconciliation.

        The note is mandatory and is retained with the decision.  There is no
        automatic reconciliation path and no replay method.
        """
        intent = self._intent(intent_id)
        if intent.state not in _BLOCKING_STATES:
            raise ValueError('Only a possibly transmitted intent can be reconciled')
        if not isinstance(decision, ReconciliationDecision):
            raise ValueError('A reconciliation decision is required')
        if not isinstance(note, str) or not note:
            raise ValueError('A reconciliation note is required')
        t = self._clock() if now is None else now
        self._intents[intent_id] = replace(
            intent, state=IntentState.RECONCILED, durable=False,
            reconciliation=decision, reconciliation_note=note,
            reconciled_at=t, reconciled_wall=self._wall_clock(),
        )
        return self._intents[intent_id]

    def snapshot(self) -> tuple:
        return tuple(self._intents[i] for i in self._order)

    def export_state(self) -> dict:
        """Serialize for caller-managed storage or the durable backend.

        Monotonic timestamps are retained for diagnostics only; restore treats
        them as non-portable and relies on wall times for the audit trail.
        Exporting is not itself a durability guarantee.
        """
        return {
            'schema_version': self.SCHEMA_VERSION,
            'connection_generation': self._connection_generation,
            'intents': [
                {
                    'intent_id': i.intent_id,
                    'kind': i.kind.value,
                    'state': i.state.value,
                    'description': i.description,
                    'request_id': i.request_id,
                    'created_at': i.created_at,
                    'created_wall': i.created_wall,
                    'attempted_at': i.attempted_at,
                    'attempted_wall': i.attempted_wall,
                    'sent_at': i.sent_at,
                    'sent_wall': i.sent_wall,
                    'generation': i.generation,
                    'attempt_count': i.attempt_count,
                    'durable': i.durable,
                    'failure_reason': i.failure_reason,
                    'reconciled_at': i.reconciled_at,
                    'reconciled_wall': i.reconciled_wall,
                    'reconciliation': (i.reconciliation.value
                                       if i.reconciliation is not None else None),
                    'reconciliation_note': i.reconciliation_note,
                }
                for i in self.snapshot()
            ],
        }

    @classmethod
    def restore_state(cls, payload: dict, *, clock: Callable[[], float] = time.monotonic,
                      wall_clock: Callable[[], float] = time.time,
                      id_factory: Optional[Callable[[], str]] = None):
        if (not isinstance(payload, dict)
                or payload.get('schema_version') not in cls._SUPPORTED_SCHEMA_VERSIONS):
            raise ValueError('Unsupported uncertainty ledger state')
        schema = payload.get('schema_version')
        ledger = cls(clock=clock, wall_clock=wall_clock, id_factory=id_factory)
        generation = payload.get('connection_generation', 0)
        if type(generation) is not int or generation < 0:
            raise ValueError('Invalid connection generation')
        ledger._connection_generation = generation
        rows = payload.get('intents')
        if not isinstance(rows, list):
            raise ValueError('Invalid intent list')
        seen_request_ids = set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError('Invalid intent row')
            intent_id = row.get('intent_id')
            if not isinstance(intent_id, str) or not intent_id or intent_id in ledger._intents:
                raise ValueError('Invalid or duplicate intent ID')
            request_id = row.get('request_id')
            if request_id is not None:
                if not isinstance(request_id, str) or not request_id:
                    raise ValueError('Invalid request ID')
                if request_id in seen_request_ids:
                    raise ValueError('Duplicate request ID')
                seen_request_ids.add(request_id)
            attempt_count = row.get('attempt_count', 0)
            if type(attempt_count) is not int or not 0 <= attempt_count <= 1:
                raise ValueError('Invalid intent attempt count')
            raw_state = row['state']
            if schema == 1 and raw_state == 'possibly_sent_uncertain':
                raw_state = IntentState.UNCERTAIN.value
            state = IntentState(raw_state)
            durable = row.get('durable')
            if durable is not None and type(durable) is not bool:
                raise ValueError('Invalid durability flag')
            if durable is None and state in (IntentState.CONFIRMED,
                                             IntentState.RECONCILED):
                # A legacy row without durability evidence must not unblock.
                durable = False
            if state in (IntentState.CREATED, IntentState.REJECTED_BEFORE_SEND):
                if attempt_count != 0:
                    raise ValueError('Unattempted state with an attempt count')
            elif attempt_count != 1:
                raise ValueError('Transmitted state without one attempt')
            if state in (IntentState.CONFIRMED, IntentState.RECONCILED):
                if attempt_count != 1:
                    raise ValueError('Resolved state without one attempt')
            if state == IntentState.CREATED and durable is not None:
                raise ValueError('Created intent cannot have a resolved durability flag')
            intent = CommandIntent(
                intent_id=intent_id,
                kind=CommandKind(row['kind']),
                state=state,
                description=row['description'],
                created_at=None,
                created_wall=row.get('created_wall'),
                request_id=request_id,
                attempted_at=None,
                attempted_wall=row.get('attempted_wall'),
                sent_at=None,
                sent_wall=row.get('sent_wall'),
                generation=row.get('generation'),
                attempt_count=attempt_count,
                durable=durable,
                failure_reason=row.get('failure_reason'),
                reconciled_at=None,
                reconciled_wall=row.get('reconciled_wall'),
                reconciliation=(ReconciliationDecision(row['reconciliation'])
                                if row.get('reconciliation') is not None else None),
                reconciliation_note=row.get('reconciliation_note'),
            )
            if not isinstance(intent.description, str) or not intent.description:
                raise ValueError('Invalid intent description')
            if (intent.state == IntentState.RECONCILED
                    and (intent.reconciliation is None or not intent.reconciliation_note)):
                raise ValueError('Reconciled intent requires a decision and note')
            if intent.state != IntentState.RECONCILED and intent.reconciliation is not None:
                raise ValueError('Only a reconciled intent may carry a decision')
            ledger._intents[intent_id] = intent
            ledger._order.append(intent_id)
        return ledger
