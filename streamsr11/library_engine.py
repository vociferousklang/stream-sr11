"""Facade for the persistent Stream SR11 music library.

The library is transport-independent.  It stores only catalogue metadata and
reserved user-state tables; it never opens an SR11 connection.
"""
from .library_import import (
    CatalogueImporter,
    CatalogueSnapshot,
    ImportResult,
    ImportState,
    normalize_text,
)
from .library_query import LibraryQuery
from .library_store import (
    AmbiguousEntityError,
    DeviceProfile,
    LibraryConflictError,
    LibraryError,
    LibraryNotFoundError,
    LibrarySchemaError,
    LibraryStore,
    StorageGeneration,
    UnsupportedLibrarySchemaError,
)


class MusicLibrary:
    """Open one SQLite library and expose import/query operations."""

    def __init__(self, path, *, clock=None, readonly: bool = False):
        if clock is not None:
            self.store = LibraryStore(path, clock=clock, readonly=readonly)
        else:
            self.store = LibraryStore(path, readonly=readonly)
        self.store.open()
        self.importer = CatalogueImporter(self.store)
        self.query = LibraryQuery(self.store)

    def import_catalogue(self, snapshot: CatalogueSnapshot) -> ImportResult:
        return self.importer.import_catalogue(snapshot)

    def refresh_catalogue(self, browse, *, device, storage,
                          source: str = "full_catalogue_refresh", **kwargs):
        """Collect every supported catalogue context and publish if complete.

        The transport-facing refresh implementation lives in
        ``streamsr11/library_refresh.py``; this method is a convenience entry
        point so callers can use the open library directly.
        """
        from .library_refresh import FullCatalogueRefresh
        return FullCatalogueRefresh(
            self, device=device, storage=storage, source=source,
        ).refresh(browse, **kwargs)

    def query_for(self, device_profile_key: str) -> LibraryQuery:
        return LibraryQuery(self.store, device_profile_key=device_profile_key)

    @property
    def schema_version(self) -> int:
        return self.store.schema_version

    def close(self):
        self.store.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


__all__ = [
    "AmbiguousEntityError",
    "CatalogueImporter",
    "CatalogueSnapshot",
    "DeviceProfile",
    "ImportResult",
    "ImportState",
    "LibraryConflictError",
    "LibraryError",
    "LibraryNotFoundError",
    "LibraryQuery",
    "LibrarySchemaError",
    "LibraryStore",
    "MusicLibrary",
    "StorageGeneration",
    "UnsupportedLibrarySchemaError",
    "normalize_text",
]
