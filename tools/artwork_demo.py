#!/usr/bin/env python3
"""Local artwork demonstration for the Stream SR11 music library.

The catalogue database is opened read-only.  Artwork metadata is stored in a
separate SQLite database and image files live in a content-addressed cache.
No SR11 connection, playback command, catalogue write or external artwork
download occurs.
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
    ArtworkNotFoundError,
    ArtworkStore,
    ArtworkStoreMissingError,
    is_hardlinked_database,
    sqlite_sidecar_paths,
)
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


def _open_catalogue(database: str, profile_key):
    if is_hardlinked_database(database):
        raise _InputError(
            "refusing a hardlinked catalogue database alias; use the canonical "
            "path"
        )
    store = LibraryStore.open_read_only(database)
    query = LibraryQuery(store, device_profile_key=profile_key)
    return store, query


def _open_artwork(args, *, create: bool):
    database = Path(args.database).expanduser()
    artwork_db = Path(
        args.artwork_db or _default_artwork_db(args.database)
    ).expanduser()
    artwork_dir = Path(
        args.artwork_dir or _default_artwork_dir(args.database)
    ).expanduser()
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
        artwork_db,
        artwork_dir,
        protected_paths=(database,),
    )
    try:
        store.open(create=create, read_only=not create)
    except ArtworkStoreMissingError:
        return None
    return store


def _all_albums(query: LibraryQuery):
    albums = []
    offset = 0
    while True:
        page = query.albums(limit=1000, offset=offset)
        albums.extend(page.items)
        offset += len(page.items)
        if not page.has_more:
            break
    return albums


def _resolve_album(query: LibraryQuery, album_id, album_name):
    if album_id is not None:
        album = query.album(album_id)
    else:
        if not isinstance(album_name, str) or not album_name:
            raise _InputError("provide --album-id or --album-name")
        matches = query.find_albums(album_name)
        if not matches:
            raise _InputError(f"unknown album name {album_name!r}")
        if len(matches) > 1:
            raise _InputError(
                f"album name {album_name!r} is ambiguous; artwork association "
                "is refused"
            )
        album = matches[0]
    matches = query.find_albums(album.name)
    if album.ambiguous_name or len(matches) != 1:
        raise _InputError(
            f"album name {album.name!r} is ambiguous; artwork association is "
            "refused"
        )
    return album


def _album_identity(query: LibraryQuery, album):
    return query.album_identity(album.id)


def _asset_payload(asset) -> dict:
    return {
        "album_key": asset.album_key,
        "asset_id": asset.asset_id,
        "sha256": asset.sha256,
        "media_type": asset.media_type,
        "width": asset.width,
        "height": asset.height,
        "byte_size": asset.byte_size,
        "stored_path": str(asset.stored_path),
        "thumbnail_path": str(asset.thumbnail_path) if asset.thumbnail_path else None,
        "thumbnail_sha256": asset.thumbnail_sha256,
        "thumbnail_media_type": asset.thumbnail_media_type,
        "thumbnail_width": asset.thumbnail_width,
        "thumbnail_height": asset.thumbnail_height,
        "source": asset.source,
        "original_name": asset.original_name,
        "provenance": asset.provenance,
        "imported_at": asset.imported_at,
        "user_selected": asset.user_selected,
        "selected_at": asset.selected_at,
    }


def _album_status(query: LibraryQuery, store, profile_key: str):
    albums = []
    for album in _all_albums(query):
        matches = query.find_albums(album.name)
        ambiguous = bool(album.ambiguous_name or len(matches) != 1)
        identity = None if ambiguous else _album_identity(query, album)
        asset = None
        if identity is not None and store is not None:
            asset = store.get_album_artwork(
                device_profile_key=profile_key,
                album_name_exact=album.name,
                album_identity=identity.key,
            )
        albums.append({
            "album_id": album.id,
            "name": album.name,
            "ambiguous": ambiguous,
            "identity": identity.key if identity else None,
            "identity_strength": identity.strength if identity else None,
            "has_artwork": asset is not None,
            "artwork_sha256": asset.sha256 if asset else None,
            "thumbnail": bool(asset and asset.thumbnail_path),
        })
    return albums


def _command_albums(args):
    library, query = _open_catalogue(args.database, args.profile_key)
    artwork = None
    try:
        profile_key = query.stats().device_profile_key
        artwork = _open_artwork(args, create=False)
        return {
            "profile_key": profile_key,
            "albums": _album_status(query, artwork, profile_key),
        }
    finally:
        if artwork is not None:
            artwork.close()
        library.close()


def _command_report(args):
    library, query = _open_catalogue(args.database, args.profile_key)
    artwork = None
    try:
        profile_key = query.stats().device_profile_key
        artwork = _open_artwork(args, create=False)
        albums = _album_status(query, artwork, profile_key)
        with_artwork = sum(1 for album in albums if album["has_artwork"])
        ambiguous = sum(1 for album in albums if album["ambiguous"])
        current_keys = {
            album["identity"] for album in albums
            if album["identity"] is not None
        }
        associations = artwork.list_album_artwork() if artwork is not None else ()
        orphaned = [
            row for row in associations if row["album_key"] not in current_keys
        ]
        return {
            "profile_key": profile_key,
            "total_albums": len(albums),
            "with_artwork": with_artwork,
            "without_artwork": len(albums) - with_artwork,
            "ambiguous_albums": ambiguous,
            "orphaned_artwork_associations": len(orphaned),
            "albums": albums,
        }
    finally:
        if artwork is not None:
            artwork.close()
        library.close()


def _command_import(args):
    library, query = _open_catalogue(args.database, args.profile_key)
    artwork = None
    try:
        profile_key = query.stats().device_profile_key
        album = _resolve_album(query, args.album_id, args.album_name)
        identity = _album_identity(query, album)
        artwork = _open_artwork(args, create=True)
        result = artwork.import_album_artwork(
            device_profile_key=profile_key,
            album_name_exact=album.name,
            album_identity=identity.key,
            image_path=args.image,
            source=args.source,
            provenance=args.provenance,
            note=args.note,
        )
        return {
            "album_id": album.id,
            "album_name": album.name,
            "profile_key": profile_key,
            "album_identity": identity.key,
            "identity_strength": identity.strength,
            "thumbnail_generated": result.thumbnail_generated,
            "replaced_existing": result.replaced_existing,
            "thumbnail_error": result.thumbnail_error,
            "artwork": _asset_payload(result.asset),
        }
    finally:
        if artwork is not None:
            artwork.close()
        library.close()


def _assert_safe_output(output, *, database, artwork, force: bool):
    output = Path(output).expanduser()
    if output.exists() and not force:
        raise _InputError("output file already exists; use --force to overwrite")
    if output.is_dir():
        raise _InputError("output path is a directory")
    for sidecar in sqlite_sidecar_paths(database):
        if _same_path(output, sidecar):
            raise _InputError(
                "refusing to overwrite the catalogue database or its sidecar "
                "files"
            )
    for sidecar in sqlite_sidecar_paths(artwork.path):
        if _same_path(output, sidecar):
            raise _InputError(
                "refusing to overwrite the artwork database or its sidecar "
                "files"
            )
    if artwork.is_export_protected(output):
        raise _InputError(
            "refusing to overwrite a protected artwork cache or database path"
        )
    return output


def _command_get(args):
    library, query = _open_catalogue(args.database, args.profile_key)
    artwork = None
    try:
        profile_key = query.stats().device_profile_key
        album = _resolve_album(query, args.album_id, args.album_name)
        identity = _album_identity(query, album)
        artwork = _open_artwork(args, create=False)
        if artwork is None:
            raise ArtworkNotFoundError("no artwork database exists")
        asset = artwork.get_album_artwork(
            device_profile_key=profile_key,
            album_name_exact=album.name,
            album_identity=identity.key,
        )
        if asset is None:
            raise ArtworkNotFoundError(
                f"no artwork is associated with album {album.name!r}"
            )
        data = artwork.read_asset_bytes(asset, thumbnail=args.thumbnail)
        output = _assert_safe_output(
            args.output, database=Path(args.database).expanduser(),
            artwork=artwork, force=args.force,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(data)
        return {
            "album_id": album.id,
            "album_name": album.name,
            "profile_key": profile_key,
            "album_identity": identity.key,
            "output": str(output),
            "thumbnail": args.thumbnail,
            "artwork": _asset_payload(asset),
        }
    finally:
        if artwork is not None:
            artwork.close()
        library.close()


def build_parser():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--database", required=True)
        p.add_argument("--profile-key")
        p.add_argument("--artwork-db")
        p.add_argument("--artwork-dir")

    p = sub.add_parser("albums", help="list albums and artwork status")
    common(p)
    p.set_defaults(func=_command_albums)

    p = sub.add_parser("report", help="report artwork coverage")
    common(p)
    p.set_defaults(func=_command_report)

    p = sub.add_parser("import", help="import local JPEG/PNG artwork")
    common(p)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--album-id", type=int)
    group.add_argument("--album-name")
    p.add_argument("--image", required=True)
    p.add_argument("--source", default="user")
    p.add_argument("--provenance", default="user-selected")
    p.add_argument("--note")
    p.set_defaults(func=_command_import)

    p = sub.add_parser("get", help="retrieve artwork to a local file")
    common(p)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--album-id", type=int)
    group.add_argument("--album-name")
    p.add_argument("--output", required=True)
    p.add_argument("--thumbnail", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=_command_get)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        payload = args.func(args)
    except (_InputError, ArtworkError, LibraryError, LibraryNotFoundError,
            ValueError, OSError, sqlite3.Error) as exc:
        print(f"artwork demo failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
