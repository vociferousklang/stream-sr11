"""Atomic, versioned JSON journal for uncertainty intents.

The journal is the authoritative durable record for journal-backed command
history.  It uses a complete-document rewrite with a secure same-directory
temporary file, file ``fsync``, atomic ``os.replace`` and parent-directory
``fsync``.

Outcome commits are staged:

* the resolved outcome is written with a ``pending_commit`` marker;
* a second atomic write clears the marker only after the first write completed
  its required synchronisation;
* a reopened journal with a pending marker treats the affected intent as
  durability-pending and blocking;
* an explicit local recovery may re-stage and clear the marker without any
  device connection or playback command.

This establishes conservative recovery semantics, not a physical power-loss
guarantee.  A successful recovery barrier proves that the current validated
document was made durable again; it does not prove that the original commit
before the failure succeeded.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
from typing import Callable, Optional

from .uncertainty import (
    CommandIntent,
    CommandUncertaintyLedger,
    IntentState,
    TransmissionRecord,
    UncertaintyPersistence,
)


class PersistenceError(RuntimeError):
    """Base class for durable-store failures."""


class StoreMissingError(PersistenceError):
    """The expected journal is absent; explicit initialisation is required."""


class StoreAlreadyExistsError(PersistenceError):
    """Initialisation was requested but a journal already exists."""


class StoreLockedError(PersistenceError):
    """Another cooperating process holds the store lock."""


class StoreCorruptError(PersistenceError):
    """The journal is malformed, truncated or internally invalid."""


class UnsupportedStoreSchemaError(PersistenceError):
    """The journal schema version is not supported."""


class StoreScopeError(PersistenceError):
    """The journal scope does not match the configured device scope."""


class StorePermissionError(PersistenceError):
    """The journal or its directory has unsafe permissions."""


class StoreWriteError(PersistenceError):
    """An atomic update could not be completed."""


class StoreDurabilityError(StoreWriteError):
    """A synchronisation step failed after replacement."""


class StoreNotOpenError(PersistenceError):
    """The store has not been opened or initialised."""


class StoreInUseError(PersistenceError):
    """A coordinator still owns, or an operation still uses, this store."""


class StoreRevisionConflictError(PersistenceError):
    """The expected journal revision is stale."""


class StoreUnresolvedError(PersistenceError):
    """Another unresolved playback intent blocks a new pre-send record."""


class StoreRecoveryRequiredError(PersistenceError):
    """A pending outcome commit must be recovered before normal writes."""


# How long a playback command or an owner's recovery decision waits for a
# journal reader to finish.  Readers hold the lock for milliseconds; without
# this wait, a status poll at the wrong moment refused the owner's command.
WRITER_LOCK_TIMEOUT = 2.0
WRITER_LOCK_POLL = 0.01

# How many finished commands the journal keeps.  It is read in full for every
# command, so without a limit each one gets slower over months of use.
FINISHED_HISTORY = 300


class DurableUncertaintyStore(UncertaintyPersistence):
    """Versioned JSON journal with staged outcomes and lifetime locking."""

    SCHEMA_VERSION = 2
    KIND = "streamsr11-uncertainty-journal"
    requires_durable_outcome = True

    def __init__(self, path, *, scope: Optional[str] = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time,
                 lock_timeout: float = 0.0, lock_poll: float = 0.05):
        if not isinstance(path, (str, os.PathLike)):
            raise ValueError('A store path is required')
        if scope is not None and (not isinstance(scope, str) or not scope):
            raise ValueError('scope must be a nonempty string when supplied')
        if lock_timeout < 0 or lock_poll <= 0:
            raise ValueError('Invalid lock timing')
        self.path = Path(path)
        self._scope = scope
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock_timeout = lock_timeout
        self._lock_poll = lock_poll
        self._lock_path = self.path.with_name(self.path.name + '.lock')
        self._lock_fd = None
        self._document = None
        self._failed = False
        self._mutex = threading.RLock()
        self._coordinator_token = None
        self._startup_barrier_ok = False

    @property
    def is_open(self) -> bool:
        return self._document is not None and self._lock_fd is not None

    @property
    def scope(self) -> Optional[str]:
        return self._scope

    @property
    def revision(self) -> int:
        return self._document['revision'] if self._document is not None else 0

    @property
    def has_pending_commit(self) -> bool:
        return bool(self._document and self._document.get('pending_commit'))

    @property
    def startup_barrier_verified(self) -> bool:
        return self._startup_barrier_ok

    @property
    def coordinator_claimed(self) -> bool:
        return self._coordinator_token is not None

    def claim_coordinator(self):
        with self._mutex:
            self._require_open()
            if self._coordinator_token is not None:
                raise StoreInUseError('Store already has a coordinator owner')
            self._coordinator_token = object()
            return self._coordinator_token

    def release_coordinator(self, token):
        with self._mutex:
            if token is not self._coordinator_token:
                raise StoreInUseError('Store coordinator token mismatch')
            self._coordinator_token = None

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, exc, tb):
        self.close()

    # --- lifecycle -----------------------------------------------------

    def initialize_new(self):
        """Create a new empty journal; fail if a journal already exists."""
        with self._mutex:
            if self._document is not None or self._lock_fd is not None:
                raise PersistenceError('Store is already open')
            self._ensure_parent(create=True)
            self._acquire_lock()
            try:
                if self.path.exists():
                    raise StoreAlreadyExistsError(str(self.path))
                ledger = CommandUncertaintyLedger(
                    clock=self._clock, wall_clock=self._wall_clock,
                ).export_state()
                document = self._make_document(ledger, revision=1)
                self._write_document(document)
                self._document = document
                self._startup_barrier_ok = False
                return self
            except BaseException:
                self.close()
                raise

    def open(self):
        """Open and validate an existing journal; never create implicitly."""
        with self._mutex:
            if self._document is not None:
                raise PersistenceError('Store is already open')
            if not self.path.parent.exists():
                raise StoreMissingError(str(self.path))
            self._ensure_parent(create=False)
            self._acquire_lock()
            try:
                if not self.path.exists():
                    raise StoreMissingError(str(self.path))
                raw = self._read_document_text()
                try:
                    document = json.loads(raw)
                except ValueError as exc:
                    raise StoreCorruptError('journal is not valid JSON') from exc
                self._validate_document(document)
                self._document = document
                self._startup_barrier_ok = False
                return self
            except BaseException:
                self.close()
                raise

    def close(self):
        """Release ownership and the process lock; refuse while a coordinator holds it."""
        with self._mutex:
            if self._coordinator_token is not None:
                raise StoreInUseError('Cannot close a store owned by a coordinator')
            if self._lock_fd is not None:
                try:
                    self._unlock(self._lock_fd)
                finally:
                    try:
                        os.close(self._lock_fd)
                    except OSError:
                        pass
                    self._lock_fd = None
            self._document = None
            self._failed = False
            self._startup_barrier_ok = False

    def startup_barrier(self):
        """Require a successful durable write before journal-backed writes.

        The write also drops the oldest finished commands beyond
        ``FINISHED_HISTORY``; it changes nothing else.
        """
        with self._mutex:
            self._require_open()
            if self.has_pending_commit:
                raise StoreRecoveryRequiredError('pending outcome commit requires recovery')
            document = self._make_document(
                self._without_old_finished(deepcopy(self._document['ledger'])),
                revision=self._document['revision'] + 1,
            )
            self._write_document(document)
            self._document = document
            self._startup_barrier_ok = True
            return document['revision']

    def load_ledger(self) -> CommandUncertaintyLedger:
        with self._mutex:
            self._require_open()
            try:
                ledger = CommandUncertaintyLedger.restore_state(
                    deepcopy(self._document['ledger']),
                    clock=self._clock, wall_clock=self._wall_clock,
                )
            except ValueError as exc:
                raise StoreCorruptError('invalid ledger records') from exc
            pending = self._document.get('pending_commit')
            if pending:
                intent_id = pending['intent_id']
                try:
                    intent = ledger.get_intent(intent_id)
                except KeyError as exc:
                    raise StoreCorruptError('pending commit references missing intent') from exc
                if intent.state not in (IntentState.CONFIRMED, IntentState.RECONCILED):
                    raise StoreCorruptError('pending commit references non-resolved intent')
                ledger.mark_commit_pending(intent_id)
            return ledger

    # --- persistence interface ----------------------------------------

    def record_before_transmission(self, record: TransmissionRecord, *,
                                   expected_revision: Optional[int] = None) -> None:
        """Durably append or promote an unresolved pre-send intent."""
        with self._mutex:
            self._require_open()
            self._check_revision(expected_revision)
            if self.has_pending_commit:
                raise StoreRecoveryRequiredError('pending outcome commit requires recovery')
            if not isinstance(record, TransmissionRecord):
                raise ValueError('A TransmissionRecord is required')
            if not isinstance(record.generation, int) or record.generation < 0:
                raise ValueError('Invalid connection generation')
            ledger = deepcopy(self._document['ledger'])
            existing = next(
                (row for row in ledger['intents']
                 if row.get('intent_id') == record.intent_id),
                None,
            )
            if existing is not None and existing.get('state') != IntentState.CREATED.value:
                raise StoreCorruptError('intent already exists in durable journal')
            for row in ledger['intents']:
                if row.get('intent_id') == record.intent_id:
                    continue
                if self._row_blocks(row):
                    raise StoreUnresolvedError(
                        'another unresolved playback intent blocks transmission'
                    )
            ledger['connection_generation'] = max(
                ledger.get('connection_generation', 0), record.generation,
            )
            row = {
                'intent_id': record.intent_id,
                'kind': record.kind.value,
                'state': IntentState.TRANSMISSION_POSSIBLE.value,
                'description': record.description,
                'request_id': record.request_id,
                'created_at': None,
                'created_wall': record.recorded_wall,
                'attempted_at': None,
                'attempted_wall': record.recorded_wall,
                'sent_at': None,
                'sent_wall': None,
                'generation': record.generation,
                'attempt_count': 1,
                'durable': None,
                'failure_reason': None,
                'reconciled_at': None,
                'reconciled_wall': None,
                'reconciliation': None,
                'reconciliation_note': None,
            }
            ledger['intents'] = [
                row for row in ledger['intents']
                if row.get('intent_id') != record.intent_id
            ]
            ledger['intents'].append(row)
            self._commit_ledger(ledger, expected_revision=expected_revision)

    def record_outcome(self, intent: CommandIntent, *,
                       expected_revision: Optional[int] = None) -> None:
        """Durably persist a terminal/admitted intent with staged resolved commits."""
        with self._mutex:
            self._require_open()
            self._check_revision(expected_revision)
            if self.has_pending_commit:
                raise StoreRecoveryRequiredError('pending outcome commit requires recovery')
            if not isinstance(intent, CommandIntent):
                raise ValueError('A CommandIntent is required')
            ledger = deepcopy(self._document['ledger'])
            ledger['connection_generation'] = max(
                ledger.get('connection_generation', 0),
                intent.generation if intent.generation is not None else 0,
            )
            ledger['intents'] = [
                row for row in ledger['intents']
                if row.get('intent_id') != intent.intent_id
            ]
            ledger['intents'].append(self._intent_row(intent))
            if intent.state in (IntentState.CONFIRMED, IntentState.RECONCILED):
                self._staged_commit(intent, ledger, expected_revision=expected_revision)
            else:
                self._commit_ledger(ledger, expected_revision=expected_revision)

    def recover_pending_commit(self, *, expected_revision: Optional[int] = None):
        """Explicit local-only recovery of a staged outcome; no device contact.

        This re-establishes a new durability barrier for the observed resolved
        state and clears the pending marker.  It does not prove the original
        commit succeeded; it makes the current validated state durable again.
        """
        with self._mutex:
            self._require_open()
            self._check_revision(expected_revision)
            pending = self._document.get('pending_commit')
            if not pending:
                raise StoreRecoveryRequiredError('no pending outcome commit')
            ledger = self.load_ledger()
            intent = ledger.get_intent(pending['intent_id'])
            if intent.state not in (IntentState.CONFIRMED, IntentState.RECONCILED):
                raise StoreRecoveryRequiredError('pending intent is not resolved')
            ledger = CommandUncertaintyLedger.restore_state(
                deepcopy(self._document['ledger']),
                clock=self._clock, wall_clock=self._wall_clock,
            )
            self._staged_commit(
                intent, ledger.export_state(), expected_revision=expected_revision,
                allow_existing_pending=True,
            )
            return intent

    # --- document handling --------------------------------------------

    @staticmethod
    def _row_finished(row):
        """Certainly over: never sent, or resolved and durably recorded."""
        state = row.get('state')
        if state == IntentState.REJECTED_BEFORE_SEND.value:
            return True
        return (state in (IntentState.CONFIRMED.value,
                          IntentState.RECONCILED.value)
                and row.get('durable') is True)

    @classmethod
    def _without_old_finished(cls, ledger: dict) -> dict:
        """Keep every unfinished command and the newest finished ones."""
        rows = ledger['intents']
        surplus = sum(map(cls._row_finished, rows)) - FINISHED_HISTORY
        kept = []
        for row in rows:
            if surplus > 0 and cls._row_finished(row):
                surplus -= 1
            else:
                kept.append(row)
        ledger['intents'] = kept
        return ledger

    @staticmethod
    def _row_blocks(row):
        state = row.get('state')
        if state in (IntentState.TRANSMISSION_POSSIBLE.value,
                     IntentState.AWAITING_CONFIRMATION.value,
                     IntentState.UNCERTAIN.value):
            return True
        if state in (IntentState.CONFIRMED.value, IntentState.RECONCILED.value):
            return row.get('durable') is False
        return False

    def _intent_row(self, intent: CommandIntent, *, durable=None) -> dict:
        if durable is None:
            durable = intent.durable
        return {
            'intent_id': intent.intent_id,
            'kind': intent.kind.value,
            'state': intent.state.value,
            'description': intent.description,
            'request_id': intent.request_id,
            'created_at': None,
            'created_wall': intent.created_wall,
            'attempted_at': None,
            'attempted_wall': intent.attempted_wall,
            'sent_at': None,
            'sent_wall': intent.sent_wall,
            'generation': intent.generation,
            'attempt_count': intent.attempt_count,
            'durable': durable,
            'failure_reason': intent.failure_reason,
            'reconciled_at': None,
            'reconciled_wall': intent.reconciled_wall,
            'reconciliation': (intent.reconciliation.value
                               if intent.reconciliation is not None else None),
            'reconciliation_note': intent.reconciliation_note,
        }

    def _make_document(self, ledger: dict, *, revision: int,
                       pending_commit=None) -> dict:
        return {
            'schema_version': self.SCHEMA_VERSION,
            'kind': self.KIND,
            'scope': self._scope,
            'written_wall': self._wall_clock(),
            'revision': revision,
            'pending_commit': pending_commit,
            'ledger': ledger,
        }

    def _commit_ledger(self, ledger: dict, *, expected_revision=None):
        self._check_revision(expected_revision)
        try:
            restored = CommandUncertaintyLedger.restore_state(
                deepcopy(ledger), clock=self._clock, wall_clock=self._wall_clock,
            )
        except ValueError as exc:
            raise StoreCorruptError('invalid ledger replacement') from exc
        normalized = restored.export_state()
        document = self._make_document(
            normalized, revision=self._document['revision'] + 1,
        )
        self._write_document(document)
        self._document = document

    def _staged_commit(self, intent: CommandIntent, ledger: dict, *,
                       expected_revision=None, allow_existing_pending=False):
        if self.has_pending_commit and not allow_existing_pending:
            raise StoreRecoveryRequiredError('pending outcome commit requires recovery')
        candidate = deepcopy(ledger)
        for row in candidate['intents']:
            if row.get('intent_id') == intent.intent_id:
                row['durable'] = True
        try:
            restored = CommandUncertaintyLedger.restore_state(
                candidate, clock=self._clock, wall_clock=self._wall_clock,
            )
        except ValueError as exc:
            raise StoreCorruptError('invalid ledger replacement') from exc
        normalized = restored.export_state()
        # Stage the resolved row with an explicit pending marker. The row may
        # say durable=true, but load_ledger() will force it pending while the
        # marker exists.
        marker = {
            'intent_id': intent.intent_id,
            'target_state': intent.state.value,
            'started_wall': self._wall_clock(),
        }
        staged = self._make_document(
            normalized, revision=self._document['revision'] + 1,
            pending_commit=marker,
        )
        self._write_document(staged)
        self._document = staged
        cleared = self._make_document(
            normalized, revision=self._document['revision'] + 1,
            pending_commit=None,
        )
        self._write_document(cleared)
        self._document = cleared

    def _validate_document(self, document):
        if not isinstance(document, dict):
            raise StoreCorruptError('journal root is not an object')
        if document.get('schema_version') != self.SCHEMA_VERSION:
            raise UnsupportedStoreSchemaError(str(document.get('schema_version')))
        required = {
            'schema_version', 'kind', 'scope', 'written_wall', 'revision',
            'pending_commit', 'ledger',
        }
        if set(document) != required:
            raise StoreCorruptError('journal has unexpected or missing keys')
        if document['kind'] != self.KIND:
            raise StoreCorruptError('journal kind does not match')
        if document['scope'] != self._scope:
            raise StoreScopeError(
                'journal scope does not match the configured device scope'
            )
        if not isinstance(document['written_wall'], (int, float)):
            raise StoreCorruptError('invalid written_wall')
        if type(document['revision']) is not int or document['revision'] < 1:
            raise StoreCorruptError('invalid journal revision')
        if not isinstance(document['ledger'], dict):
            raise StoreCorruptError('invalid ledger object')
        pending = document['pending_commit']
        if pending is not None:
            if not isinstance(pending, dict) or set(pending) != {
                    'intent_id', 'target_state', 'started_wall'}:
                raise StoreCorruptError('invalid pending commit marker')
            if not isinstance(pending['intent_id'], str) or not pending['intent_id']:
                raise StoreCorruptError('invalid pending intent ID')
            if pending['target_state'] not in (
                    IntentState.CONFIRMED.value, IntentState.RECONCILED.value):
                raise StoreCorruptError('invalid pending target state')
            if not isinstance(pending['started_wall'], (int, float)):
                raise StoreCorruptError('invalid pending timestamp')
        try:
            restored = CommandUncertaintyLedger.restore_state(
                deepcopy(document['ledger']),
                clock=self._clock, wall_clock=self._wall_clock,
            )
        except ValueError as exc:
            raise StoreCorruptError('invalid ledger records') from exc
        if pending is not None:
            try:
                intent = restored.get_intent(pending['intent_id'])
            except KeyError as exc:
                raise StoreCorruptError('pending commit references missing intent') from exc
            if intent.state.value != pending['target_state']:
                raise StoreCorruptError('pending commit target does not match intent')
            if intent.durable is not True:
                raise StoreCorruptError('pending commit requires a staged resolved record')

    def _check_revision(self, expected_revision):
        if expected_revision is None:
            return
        if type(expected_revision) is not int:
            raise ValueError('expected_revision must be an integer')
        if self._document is None or expected_revision != self._document['revision']:
            raise StoreRevisionConflictError(
                f'journal revision changed: expected {expected_revision}, '
                f'current {self.revision}'
            )

    # --- filesystem and locking ---------------------------------------

    def _require_open(self):
        if self._document is None:
            raise StoreNotOpenError('Store is not open')
        if self._failed:
            raise StoreDurabilityError('Store is unusable after a durability failure')

    def _ensure_parent(self, *, create: bool):
        parent = self.path.parent
        if not parent.exists():
            if not create:
                raise StoreMissingError(str(self.path))
            os.makedirs(parent, mode=0o700, exist_ok=True)
        mode = stat.S_IMODE(parent.stat().st_mode)
        if mode & 0o077:
            raise StorePermissionError(
                f'Store directory must not be group/world accessible: {parent}'
            )

    def _read_document_text(self):
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        try:
            fd = os.open(self.path, flags)
        except OSError as exc:
            raise StorePermissionError(
                f'Store file cannot be opened safely: {self.path}: {exc}'
            ) from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise StorePermissionError('Store journal must be a regular file')
            mode = stat.S_IMODE(info.st_mode)
            if mode & 0o077:
                raise StorePermissionError(
                    f'Store file must not be group/world accessible: {self.path}'
                )
            with os.fdopen(fd, 'r', encoding='utf-8') as handle:
                fd = None
                return handle.read()
        finally:
            if fd is not None:
                os.close(fd)

    def _acquire_lock(self):
        if self._lock_fd is not None:
            return
        flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(self._lock_path, flags, 0o600)
        try:
            os.chmod(self._lock_path, 0o600)
            # Real time, not the injected clock: this bounds a real wait.
            deadline = time.monotonic() + self._lock_timeout
            while True:
                try:
                    self._flock(fd, exclusive=True, nonblocking=True)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise StoreLockedError(str(self._lock_path))
                    time.sleep(self._lock_poll)
            self._lock_fd = fd
        except BaseException:
            os.close(fd)
            raise

    @staticmethod
    def _flock(fd, *, exclusive: bool, nonblocking: bool):
        import fcntl
        operation = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        if nonblocking:
            operation |= fcntl.LOCK_NB
        fcntl.flock(fd, operation)

    @staticmethod
    def _unlock(fd):
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)

    def _write_document(self, document):
        self._validate_document(document)
        data = (
            json.dumps(document, sort_keys=True, separators=(',', ':'),
                       ensure_ascii=False)
            + '\n'
        ).encode('utf-8')
        parent = self.path.parent
        temp_fd = None
        temp_path = None
        replaced = False
        try:
            temp_fd, temp_path = tempfile.mkstemp(
                prefix=f'.{self.path.name}.tmp-', dir=str(parent),
            )
            os.chmod(temp_path, 0o600)
            with os.fdopen(temp_fd, 'wb') as handle:
                temp_fd = None
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
            replaced = True
            os.chmod(self.path, 0o600)
            self._fsync_directory(parent)
        except BaseException as exc:
            if temp_fd is not None:
                try:
                    os.close(temp_fd)
                except OSError:
                    pass
            if temp_path is not None and not replaced:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
            if replaced:
                self._failed = True
                raise StoreDurabilityError(
                    f'atomic replacement succeeded but durability failed: {exc}'
                ) from exc
            raise StoreWriteError(f'atomic journal update failed: {exc}') from exc

    @staticmethod
    def _fsync_directory(directory):
        fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
