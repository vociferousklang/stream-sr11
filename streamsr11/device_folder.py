"""One private folder per SR11, and the first creation of its journal.

Everything the app keeps about an SR11 lives in one folder, by default under
``~/Library/Application Support/Stream SR11/Devices``.  The journal is the
safety record of playback commands.  It is created automatically only for a
device that never had one: once ``device.json`` says a journal was created, a
missing journal is an error and is never silently replaced.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import tempfile

from .persistence import (
    DurableUncertaintyStore,
    StoreAlreadyExistsError,
)


APP_FOLDER_NAME = "Stream SR11"
DEFAULT_DEVICE_ID = "sr11"
_DEVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_JOURNAL_LOCK_WAIT = 2.0


class DeviceFolderError(RuntimeError):
    """The device folder cannot be used safely."""


class JournalLostError(DeviceFolderError):
    """The journal existed before and is now missing."""


def default_devices_root() -> Path:
    return (
        Path.home() / "Library" / "Application Support"
        / APP_FOLDER_NAME / "Devices"
    )


@dataclass(frozen=True)
class DeviceFolder:
    """Fixed file names inside one SR11's folder."""

    root: Path

    @classmethod
    def for_device(cls, device_id: str = DEFAULT_DEVICE_ID,
                   devices_root=None) -> "DeviceFolder":
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("invalid device ID")
        base = Path(devices_root) if devices_root else default_devices_root()
        return cls(base / device_id)

    @property
    def catalogue(self) -> Path:
        return self.root / "library.sqlite"

    @property
    def artwork_db(self) -> Path:
        return self.root / "artwork.sqlite"

    @property
    def artwork_dir(self) -> Path:
        return self.root / "artwork"

    @property
    def queue_db(self) -> Path:
        return self.root / "queue.sqlite"

    @property
    def user_db(self) -> Path:
        return self.root / "favourites-and-history.sqlite"

    @property
    def playlists_db(self) -> Path:
        return self.root / "playlists.sqlite"

    @property
    def song_details_db(self) -> Path:
        return self.root / "song-details.sqlite"

    @property
    def album_info_db(self) -> Path:
        return self.root / "album-info.sqlite"

    @property
    def journal(self) -> Path:
        return self.root / "journal.json"

    @property
    def marker(self) -> Path:
        return self.root / "device.json"

    def ensure(self) -> "DeviceFolder":
        """Create the folder, readable only by this user."""
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.is_symlink() or not self.root.is_dir():
            raise DeviceFolderError("the device folder is not a real folder")
        os.chmod(self.root, 0o700)
        return self

    def ensure_journal(self, *, scope: str) -> Path:
        """Return the journal, creating it only for a brand-new device."""
        self.ensure()
        if not self.journal.exists():
            if self._journal_was_created():
                raise JournalLostError(
                    "the safety record for this SR11 is missing. It was "
                    "created earlier, so Stream SR11 will not replace it by "
                    "itself. Restore journal.json from a backup before "
                    "connecting"
                )
            store = DurableUncertaintyStore(
                self.journal, scope=scope, lock_timeout=_JOURNAL_LOCK_WAIT,
            )
            try:
                store.initialize_new()
                store.startup_barrier()
            except StoreAlreadyExistsError:
                pass  # another Stream SR11 process created it first
            finally:
                store.close()
        # Also heals a stop between creating the journal and this marker.
        self._record_journal_created()
        return self.journal

    def _journal_was_created(self) -> bool:
        try:
            document = json.loads(self.marker.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False
        except (OSError, ValueError) as exc:
            # An unreadable marker still proves this is not a new device.
            raise DeviceFolderError(
                "device.json cannot be read, so Stream SR11 cannot tell whether "
                "this SR11 already had a safety record"
            ) from exc
        if not isinstance(document, dict):
            raise DeviceFolderError("device.json is not valid")
        return document.get("journal_created") is True

    def _record_journal_created(self):
        try:
            if self._journal_was_created():
                return
        except DeviceFolderError:
            pass  # the journal is present, so rewrite a damaged marker
        descriptor, temporary = tempfile.mkstemp(
            dir=self.root, prefix=".device-", suffix=".json",
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"schema": 1, "journal_created": True}, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.marker)
        except BaseException:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            raise
