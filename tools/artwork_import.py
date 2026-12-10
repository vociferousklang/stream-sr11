#!/usr/bin/env python3
"""Bulk local artwork import for the Stream SR11 music library.

Scans a music directory, reads FLAC/MP3 tags and embedded pictures with
Mutagen, prefers embedded front covers over folder artwork, matches albums
against the read-only Stream SR11 catalogue and imports artwork through the
existing content-addressed artwork store.

The default is a dry run.  Pass ``--apply`` to populate the artwork cache.
Source music files, tags, directories and embedded artwork are never modified.
No SR11 connection, playback command or external metadata service is used.
"""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from streamsr11.artwork import (  # noqa: E402
    ArtworkError,
    ArtworkStore,
    ArtworkStoreMissingError,
    is_hardlinked_database,
    sqlite_sidecar_paths,
)
from streamsr11.artwork_import import run_bulk_import  # noqa: E402
from streamsr11.library_query import LibraryQuery  # noqa: E402
from streamsr11.library_store import (  # noqa: E402
    LibraryError,
    LibraryNotFoundError,
    LibraryStore,
)


class _InputError(Exception):
    pass


def _default_artwork_db(database: str) -> str:
    return str(Path(database).with_suffix(".artwork.sqlite"))


def _default_artwork_dir(database: str) -> str:
    return str(Path(database).with_suffix(".artwork"))


def _same_path(left, right) -> bool:
    try:
        left = Path(left).expanduser().resolve()
        right = Path(right).expanduser().resolve()
    except OSError:
        return False
    if left == right:
        return True
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _within(path, directory) -> bool:
    try:
        path = Path(path).expanduser().resolve()
        directory = Path(directory).expanduser().resolve()
    except OSError:
        return False
    return path == directory or directory in path.parents


def _open_catalogue(database: str, profile_key):
    if is_hardlinked_database(database):
        raise _InputError(
            "refusing a hardlinked catalogue database alias; use the canonical "
            "path"
        )
    store = LibraryStore.open_read_only(database)
    query = LibraryQuery(store, device_profile_key=profile_key)
    return store, query


def _open_artwork(database: Path, artwork_db: Path, artwork_dir: Path, *,
                  create: bool):
    if is_hardlinked_database(database):
        raise _InputError(
            "refusing a hardlinked catalogue database alias; use the canonical "
            "path"
        )
    if create and is_hardlinked_database(artwork_db):
        raise _InputError(
            "refusing a hardlinked artwork database alias; use the canonical "
            "path"
        )
    if _same_path(artwork_db, database):
        raise _InputError("artwork database cannot be the catalogue database")
    if _same_path(artwork_dir, database):
        raise _InputError("artwork cache cannot be the catalogue database")
    for sidecar in sqlite_sidecar_paths(database):
        if _same_path(artwork_db, sidecar):
            raise _InputError(
                "artwork database cannot be a catalogue database sidecar file"
            )
        if _same_path(artwork_dir, sidecar):
            raise _InputError(
                "artwork cache cannot be a catalogue database sidecar file"
            )
    store = ArtworkStore(
        artwork_db, artwork_dir, protected_paths=(database,),
    )
    try:
        store.open(create=create, read_only=not create)
    except ArtworkStoreMissingError:
        return None
    return store


def build_parser():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--music-dir", required=True,
                        help="music directory to scan recursively")
    parser.add_argument("--database", required=True,
                        help="existing Stream SR11 catalogue database (read-only)")
    parser.add_argument("--profile-key",
                        help="device profile key (default: catalogue default)")
    parser.add_argument("--artwork-db",
                        help="artwork database (default: sibling .artwork.sqlite)")
    parser.add_argument("--artwork-dir",
                        help="artwork cache directory (default: sibling .artwork)")
    parser.add_argument("--apply", action="store_true",
                        help="populate the artwork cache (default: dry run)")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    database = Path(args.database).expanduser()
    music_dir = Path(args.music_dir).expanduser()
    artwork_db = Path(
        args.artwork_db or _default_artwork_db(args.database)
    ).expanduser()
    artwork_dir = Path(
        args.artwork_dir or _default_artwork_dir(args.database)
    ).expanduser()
    store = None
    library = None
    try:
        if not music_dir.is_dir():
            raise _InputError(f"music directory not found: {music_dir}")
        if _within(artwork_db, music_dir):
            raise _InputError(
                "artwork database must not be inside the music directory"
            )
        if _within(artwork_dir, music_dir):
            raise _InputError(
                "artwork cache must not be inside the music directory"
            )
        library, query = _open_catalogue(args.database, args.profile_key)
        profile_key = query.stats().device_profile_key
        store = _open_artwork(
            database, artwork_db, artwork_dir, create=args.apply,
        )
        report = run_bulk_import(
            music_dir=music_dir,
            query=query,
            store=store,
            profile_key=profile_key,
            apply=args.apply,
        )
    except (_InputError, ArtworkError, LibraryError, LibraryNotFoundError,
            ValueError, OSError, sqlite3.Error) as exc:
        print(f"bulk artwork import failed: {exc}", file=sys.stderr)
        return 2
    finally:
        if store is not None:
            store.close()
        if library is not None:
            library.close()
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
