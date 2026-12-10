"""Validated selection targets, evidence and timing models.

A ``SelectionTarget`` is immutable and carries the exact identity, context,
position, selector, suffix and validation evidence for one selection. Only the
resolver inside ``LocalSession`` holds the private construction token, so a
caller cannot create an unverified target and pass it to the write engine.
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from .library import BrowseContext, Track

_TARGET_TOKEN = object()

class SelectionMismatchError(ValueError):
    """Explicit expected identity, total or position mismatch; never fallback."""


SELECTORS = {
    BrowseContext.ALL_SONGS: '0001',
    BrowseContext.ARTIST_TRACKS: '0002',
    BrowseContext.ALBUM_TRACKS: '0003',
    BrowseContext.GENRE_TRACKS: '000a',
}


class SelectionSource(str, Enum):
    FULL_LISTING = "full_listing"
    TARGETED_PAGE = "targeted_page"


@dataclass(frozen=True)
class SelectionEvidence:
    source: SelectionSource
    reported_total: int
    page_offset: Optional[int] = None
    page_row_index: Optional[int] = None
    page_size: Optional[int] = None
    page_complete: Optional[bool] = None
    listing_pages: Optional[int] = None
    listing_complete: Optional[bool] = None
    note: str = ""


@dataclass(frozen=True)
class SelectionTimings:
    connection_seconds: Optional[float] = None
    identity_seconds: Optional[float] = None
    readiness_seconds: Optional[float] = None
    context_validation_seconds: Optional[float] = None
    page_retrieval_seconds: Optional[float] = None
    selection_write_seconds: Optional[float] = None
    matching_status_seconds: Optional[float] = None
    playing_state_seconds: Optional[float] = None
    current_identity_seconds: Optional[float] = None
    progress_confirmation_seconds: Optional[float] = None
    total_seconds: Optional[float] = None
    network_requests: Optional[int] = None


@dataclass(frozen=True)
class SelectionTarget:
    device_identity: str
    context: BrowseContext
    context_name: Optional[str]
    position: int
    track: Track
    expected_id: int
    expected_title: str
    expected_total: Optional[int]
    selector: str
    suffix: str
    evidence: SelectionEvidence
    session_token: object = field(default=None, repr=False, compare=False)
    operation_token: object = field(default=None, repr=False, compare=False)
    _token: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if self._token is not _TARGET_TOKEN:
            raise ValueError('SelectionTarget must be created by a validated resolver')
        if self.session_token is None or self.operation_token is None:
            raise ValueError('SelectionTarget must be bound to a session and operation')
        if not isinstance(self.device_identity, str) or not self.device_identity:
            raise ValueError('SelectionTarget requires a device identity')
        if not isinstance(self.context, BrowseContext):
            raise ValueError('SelectionTarget requires a browse context')
        if type(self.position) is not int or not 0 <= self.position <= 0xffff:
            raise ValueError('SelectionTarget position is outside the four-hex range')
        if not isinstance(self.track, Track):
            raise ValueError('SelectionTarget requires a typed track')
        if type(self.expected_id) is not int or self.expected_id < 0:
            raise ValueError('SelectionTarget expected ID is invalid')
        if not isinstance(self.expected_title, str) or not self.expected_title:
            raise ValueError('SelectionTarget expected title is invalid')
        if self.track.id != self.expected_id or self.track.title != self.expected_title:
            raise ValueError('SelectionTarget track does not match the expected identity')
        if self.selector != SELECTORS.get(self.context):
            raise ValueError('SelectionTarget selector does not match the context')
        if not isinstance(self.suffix, str) or not self.suffix.isascii() or '\x00' in self.suffix:
            raise ValueError('SelectionTarget suffix must be ASCII')
        if self.context == BrowseContext.ALL_SONGS:
            if self.context_name is not None or self.suffix:
                raise ValueError('All Songs target must not carry a context name')
        else:
            if not isinstance(self.context_name, str) or not self.context_name:
                raise ValueError('SelectionTarget requires a context name')
            if self.suffix != self.context_name:
                raise ValueError('SelectionTarget suffix must equal the context name')
        if not isinstance(self.evidence, SelectionEvidence):
            raise ValueError('SelectionTarget requires validation evidence')
        if type(self.evidence.reported_total) is not int or self.evidence.reported_total < 0:
            raise ValueError('SelectionEvidence reported total is invalid')
        if self.expected_total is not None:
            if type(self.expected_total) is not int or self.expected_total < 0:
                raise ValueError('SelectionTarget expected total is invalid')
            if self.expected_total != self.evidence.reported_total:
                raise ValueError('SelectionTarget expected total does not match evidence')
