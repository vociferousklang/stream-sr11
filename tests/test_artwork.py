"""Offline tests for local artwork and metadata foundations."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from unittest import mock

from PIL import Image

from tools import artwork_demo as demo
from streamsr11.artwork import (
    ArtworkCorruptError,
    ArtworkDependencyError,
    ArtworkMigrationRequiredError,
    ArtworkStore,
    ArtworkStoreMissingError,
    ArtworkValidationError,
    AlbumEnrichment,
    ArtistEnrichment,
    album_identity_key,
    album_key,
    artist_key,
    inspect_image,
)
from streamsr11.library import (
    Album,
    Artist,
    BrowseContext,
    Genre,
    PaginationDiagnostics,
    PaginationResult,
    Track,
)
from streamsr11.library_engine import MusicLibrary
from streamsr11.library_query import LibraryQuery
from streamsr11.library_store import LibraryStore


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def image_bytes(fmt="PNG", size=(2, 2), color=(255, 0, 0)):
    output = io.BytesIO()
    Image.new("RGB", size, color).save(output, format=fmt)
    return output.getvalue()


def png_without_idat():
    def chunk(kind, payload):
        return (
            len(payload).to_bytes(4, "big") + kind + payload
            + (zlib.crc32(kind + payload) & 0xFFFFFFFF).to_bytes(4, "big")
        )

    return (
        PNG_SIGNATURE
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
        + chunk(b"IEND", b"")
    )


def _result(context, rows):
    return PaginationResult(
        context=context,
        rows=tuple(rows),
        reported_total=len(rows),
        retrieved_count=len(rows),
        pages=1,
        complete=True,
        reason=None,
        diagnostics=PaginationDiagnostics(),
    )


def catalogue_snapshot(*, album_names=("Unique Album", "Shared Album", "Shared Album"),
                       tracks_by_album=None, track_title="Track 1",
                       artist="Artist"):
    from streamsr11.library_import import CatalogueSnapshot
    from streamsr11.library_store import DeviceProfile, StorageGeneration

    if tracks_by_album is None:
        tracks_by_album = {
            name: [(track_title, artist)]
            for name in album_names if album_names.count(name) == 1
        }
    all_songs = []
    album_tracks = {}
    next_id = 1
    for name, rows in tracks_by_album.items():
        track_rows = []
        for title, artist_name in rows:
            all_songs.append(Track(next_id, title, artist_name))
            track_rows.append(Track(next_id, title, artist_name, album=name))
            next_id += 1
        album_tracks[name] = _result(BrowseContext.ALBUM_TRACKS, track_rows)
    if not all_songs:
        all_songs.append(Track(1, track_title, artist))
    albums = [
        Album(name, max(1, len(tracks_by_album.get(name, []))))
        for name in album_names
    ]
    return CatalogueSnapshot(
        device=DeviceProfile(
            "art-profile", display_name="Artwork Fixture",
            host="127.0.0.1", port=12100,
        ),
        storage=StorageGeneration(1, "udisk1"),
        all_songs=_result(BrowseContext.ALL_SONGS, all_songs),
        albums=_result(BrowseContext.ALBUM, albums),
        artists=_result(BrowseContext.ARTIST, [Artist("Artist", 1)]),
        genres=_result(BrowseContext.GENRE, [Genre("Rock", 1)]),
        album_tracks=album_tracks,
    )


def run_cli(*arguments):
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = demo.main(list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


def store_state(root):
    """Capture file contents, modes and mtimes under a directory."""
    root = Path(root)
    state = {}
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        if path.is_dir():
            state[relative + "/"] = (path.stat().st_mode & 0o777,)
        elif path.is_file():
            state[relative] = (
                path.stat().st_size,
                hashlib.sha256(path.read_bytes()).hexdigest(),
                path.stat().st_mode & 0o777,
                path.stat().st_mtime_ns,
            )
    return state


class ArtworkStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.db_path = self.directory / "artwork.sqlite"
        self.art_dir = self.directory / "artwork"

    def store(self, **kwargs):
        store = ArtworkStore(self.db_path, self.art_dir, **kwargs)
        self.addCleanup(store.close)
        return store.open()

    def test_open_reopen_schema_and_permissions(self):
        store = self.store()
        self.assertEqual(store.schema_version, 2)
        tables = {
            row["name"] for row in store.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        for name in (
            "artwork_assets", "album_artwork", "album_enrichment",
            "artist_enrichment", "artwork_schema_migrations",
        ):
            self.assertIn(name, tables)
        columns = {
            row["name"] for row in store.connection.execute(
                "PRAGMA table_info(artwork_assets)"
            )
        }
        self.assertIn("thumbnail_sha256", columns)
        self.assertEqual(self.db_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.art_dir.stat().st_mode & 0o777, 0o700)
        store.close()
        reopened = ArtworkStore(self.db_path, self.art_dir).open()
        try:
            self.assertEqual(reopened.schema_version, 2)
        finally:
            reopened.close()

    def test_missing_store_can_be_opened_without_create(self):
        with self.assertRaises(ArtworkStoreMissingError):
            ArtworkStore(self.db_path, self.art_dir).open(create=False)

    def test_read_only_missing_store_creates_nothing(self):
        missing_db = self.directory / "missing.sqlite"
        missing_dir = self.directory / "missing-artwork"
        with self.assertRaises(ArtworkStoreMissingError):
            ArtworkStore(missing_db, missing_dir).open_read_only()
        self.assertFalse(missing_db.exists())
        self.assertFalse(missing_dir.exists())

    def test_read_only_open_does_not_modify_existing_store(self):
        store = self.store()
        image = self.directory / "cover.png"
        image.write_bytes(image_bytes("PNG", (20, 20)))
        store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Read Only",
            image_path=image,
        )
        store.close()
        before = store_state(self.directory)
        readonly = ArtworkStore(self.db_path, self.art_dir).open_read_only()
        try:
            self.assertEqual(readonly.schema_version, 2)
            self.assertEqual(
                readonly.list_album_artwork()[0]["album_name_exact"],
                "Read Only",
            )
            with self.assertRaises(Exception):
                readonly.import_album_artwork_bytes(
                    device_profile_key="art-profile",
                    album_name_exact="Write",
                    data=image_bytes("PNG"),
                )
        finally:
            readonly.close()
        self.assertEqual(store_state(self.directory), before)

    def test_read_only_open_with_pending_wal_uses_snapshot(self):
        store = self.store()
        store.connection.execute("PRAGMA wal_autocheckpoint = 0")
        image = self.directory / "cover.png"
        image.write_bytes(image_bytes("PNG", (20, 20)))
        store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Pending WAL",
            image_path=image,
        )
        wal = Path(str(self.db_path) + "-wal")
        self.assertTrue(wal.exists())
        self.assertGreater(wal.stat().st_size, 0)
        before = store_state(self.directory)
        readonly = ArtworkStore(self.db_path, self.art_dir).open_read_only()
        try:
            self.assertEqual(
                readonly.list_album_artwork()[0]["album_name_exact"],
                "Pending WAL",
            )
        finally:
            readonly.close()
        self.assertEqual(store_state(self.directory), before)
        store.close()

    def test_read_only_open_reports_migration_required_without_writing(self):
        store = self.store()
        image = self.directory / "cover.png"
        image.write_bytes(image_bytes("PNG", (20, 20)))
        store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Old Schema",
            image_path=image,
        )
        store.close()
        connection = sqlite3.connect(str(self.db_path))
        try:
            connection.execute("PRAGMA user_version = 1")
            connection.commit()
        finally:
            connection.close()
        before = store_state(self.directory)
        with self.assertRaises(ArtworkMigrationRequiredError):
            ArtworkStore(self.db_path, self.art_dir).open_read_only()
        self.assertEqual(store_state(self.directory), before)
        connection = sqlite3.connect(str(self.db_path))
        try:
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone()[0], 1,
            )
        finally:
            connection.close()

    def test_import_png_and_retrieve(self):
        store = self.store()
        image = self.directory / "cover.png"
        data = image_bytes("PNG", (100, 80))
        image.write_bytes(data)
        result = store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Unique Album",
            image_path=image,
        )
        self.assertTrue(result.asset.sha256)
        self.assertEqual(result.asset.media_type, "image/png")
        self.assertEqual((result.asset.width, result.asset.height), (100, 80))
        self.assertTrue(result.thumbnail_generated)
        self.assertTrue(result.asset.stored_path.exists())
        self.assertEqual(result.asset.stored_path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(result.asset.user_selected)
        self.assertIsNotNone(result.asset.thumbnail_sha256)
        asset = store.get_album_artwork(
            device_profile_key="art-profile", album_name_exact="Unique Album",
        )
        self.assertEqual(asset.sha256, result.asset.sha256)
        self.assertEqual(store.read_asset_bytes(asset), data)

    def test_jpeg_thumbnail_dimensions_and_hash(self):
        store = self.store()
        image = self.directory / "cover.jpg"
        data = image_bytes("JPEG", (1000, 800))
        image.write_bytes(data)
        result = store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="JPEG Album",
            image_path=image,
        )
        self.assertEqual(result.asset.media_type, "image/jpeg")
        self.assertEqual((result.asset.width, result.asset.height), (1000, 800))
        self.assertTrue(result.thumbnail_generated)
        self.assertEqual(
            (result.asset.thumbnail_width, result.asset.thumbnail_height),
            (512, 410),
        )
        self.assertEqual(
            result.asset.thumbnail_sha256,
            hashlib.sha256(result.asset.thumbnail_path.read_bytes()).hexdigest(),
        )
        thumbnail = store.read_asset_bytes(result.asset, thumbnail=True)
        info = inspect_image(thumbnail)
        self.assertEqual((info.width, info.height), (512, 410))

    def test_thumbnail_factory_failure_is_safe(self):
        def broken(data, media_type, max_size):
            raise RuntimeError("thumbnail backend failed")

        store = self.store(thumbnail_factory=broken)
        image = self.directory / "cover.png"
        image.write_bytes(image_bytes("PNG"))
        result = store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="No Thumb",
            image_path=image,
        )
        self.assertFalse(result.thumbnail_generated)
        self.assertIn("thumbnail backend failed", result.thumbnail_error)
        self.assertIsNone(result.asset.thumbnail_path)

    def test_oversized_injected_thumbnail_is_not_stored(self):
        def oversized(data, media_type, max_size):
            return image_bytes("PNG", (20, 20)), "image/png"

        store = self.store(thumbnail_factory=oversized, thumbnail_max_size=10)
        image = self.directory / "cover.png"
        image.write_bytes(image_bytes("PNG"))
        result = store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Oversized Thumb",
            image_path=image,
        )
        self.assertFalse(result.thumbnail_generated)
        self.assertIsNotNone(result.thumbnail_error)
        self.assertIsNone(result.asset.thumbnail_path)

    def test_invalid_images_are_rejected(self):
        store = self.store()
        good = image_bytes("PNG", (10, 10))
        cases = {
            "text": b"not an image",
            "missing_idat": png_without_idat(),
            "truncated": good[:20],
            "gif": b"GIF89a" + b"\x00" * 20,
        }
        for label, data in cases.items():
            with self.subTest(label=label):
                path = self.directory / f"{label}.bin"
                path.write_bytes(data)
                with self.assertRaises(ArtworkValidationError):
                    store.import_album_artwork(
                        device_profile_key="art-profile",
                        album_name_exact="Bad",
                        image_path=path,
                    )
        self.assertIsNone(store.get_album_artwork(
            device_profile_key="art-profile", album_name_exact="Bad",
        ))

    def test_other_formats_never_reach_their_decoders(self):
        for fmt in ("GIF", "BMP", "TIFF", "PPM", "ICO"):
            size = (16, 16) if fmt == "ICO" else (4, 4)
            data = image_bytes(fmt, size)
            with self.subTest(format=fmt):
                # Pillow itself can read it; the app must refuse it first.
                with Image.open(io.BytesIO(data)) as readable:
                    decoder = type(readable)
                with mock.patch.object(
                        decoder, "_open", side_effect=AssertionError("decoded")):
                    with self.assertRaisesRegex(
                            ArtworkValidationError, "only PNG and JPEG"):
                        inspect_image(data)

    def test_size_and_pixel_limits(self):
        path = self.directory / "large.png"
        path.write_bytes(image_bytes("PNG", (20, 20)))
        small_bytes = self.store(max_bytes=20)
        with self.assertRaises(ArtworkValidationError):
            small_bytes.import_album_artwork(
                device_profile_key="art-profile",
                album_name_exact="Large",
                image_path=path,
            )
        self.store(max_pixels=100).close()
        limited = ArtworkStore(self.db_path, self.art_dir, max_pixels=100)
        self.addCleanup(limited.close)
        limited.open()
        with self.assertRaises(ArtworkValidationError):
            limited.import_album_artwork(
                device_profile_key="art-profile",
                album_name_exact="Pixels",
                image_path=path,
            )

    def test_reimport_updates_selection_and_preserves_asset(self):
        store = self.store()
        first = self.directory / "first.png"
        second = self.directory / "second.png"
        first.write_bytes(image_bytes("PNG", (10, 10), (255, 0, 0)))
        second.write_bytes(image_bytes("PNG", (10, 10), (0, 0, 255)))
        one = store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Replace",
            image_path=first,
        )
        two = store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Replace",
            image_path=second,
        )
        self.assertTrue(two.replaced_existing)
        self.assertNotEqual(one.asset.sha256, two.asset.sha256)
        self.assertTrue(one.asset.stored_path.exists())
        current = store.get_album_artwork(
            device_profile_key="art-profile", album_name_exact="Replace",
        )
        self.assertEqual(current.sha256, two.asset.sha256)
        count = store.connection.execute(
            "SELECT COUNT(*) FROM artwork_assets"
        ).fetchone()[0]
        self.assertEqual(count, 2)

    def test_corrupt_or_missing_cached_file_is_detected(self):
        store = self.store()
        path = self.directory / "cover.png"
        path.write_bytes(image_bytes("PNG"))
        result = store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Corrupt",
            image_path=path,
        )
        result.asset.stored_path.write_bytes(b"corrupt")
        with self.assertRaises(ArtworkCorruptError):
            store.read_asset_bytes(result.asset)
        result.asset.stored_path.unlink()
        with self.assertRaises(ArtworkCorruptError):
            store.read_asset_bytes(result.asset)

    def test_substituted_thumbnail_is_detected(self):
        store = self.store()
        path = self.directory / "cover.png"
        path.write_bytes(image_bytes("PNG", (10, 10)))
        result = store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Thumb Corrupt",
            image_path=path,
        )
        result.asset.thumbnail_path.write_bytes(
            image_bytes("PNG", (5, 5), (0, 255, 0))
        )
        with self.assertRaises(ArtworkCorruptError):
            store.read_asset_bytes(result.asset, thumbnail=True)

    def test_missing_and_removed_artwork(self):
        store = self.store()
        self.assertIsNone(store.get_album_artwork(
            device_profile_key="art-profile", album_name_exact="None",
        ))
        path = self.directory / "cover.png"
        path.write_bytes(image_bytes("PNG"))
        store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Remove",
            image_path=path,
        )
        self.assertTrue(store.remove_album_artwork(
            device_profile_key="art-profile", album_name_exact="Remove",
        ))
        self.assertIsNone(store.get_album_artwork(
            device_profile_key="art-profile", album_name_exact="Remove",
        ))
        self.assertFalse(store.remove_album_artwork(
            device_profile_key="art-profile", album_name_exact="Remove",
        ))

    def test_album_identity_keys_are_deterministic_and_distinct(self):
        self.assertEqual(
            album_identity_key("p", "Album", ("A",), ("A",), 1),
            album_identity_key("p", "Album", ("A",), ("A",), 1),
        )
        self.assertNotEqual(
            album_identity_key("p", "Album", ("A",), ("A",), 1),
            album_identity_key("p", "Album", ("B",), ("B",), 1),
        )
        self.assertNotEqual(
            album_identity_key("p", "Album", ("A",), ("A",), 1),
            album_identity_key("p", "Album", ("A",), ("A",), 2),
        )
        self.assertEqual(album_key("p", "Album"), album_key("p", "Album"))
        self.assertEqual(artist_key("p", "Artist"), artist_key("p", "Artist"))

    def test_metadata_enrichment_roundtrip_and_validation(self):
        store = self.store()
        key = album_identity_key("art-profile", "Unique Album", ("Artist",), ("Artist",), 1)
        album = AlbumEnrichment(
            album_key=key,
            device_profile_key="art-profile",
            album_name_exact="Unique Album",
            release_year=1986,
            edition="Deluxe",
            label="Warner",
            musicbrainz_release_id="release-id",
            musicbrainz_release_group_id="group-id",
            artist_display="Max Orwin",
            artwork_provenance="user-selected",
            source="local",
            confidence=0.9,
            note="test",
        )
        stored = store.upsert_album_enrichment(album)
        self.assertEqual(stored.release_year, 1986)
        self.assertEqual(stored.musicbrainz_release_id, "release-id")
        self.assertEqual(
            store.get_album_enrichment(key).artist_display, "Max Orwin",
        )
        akey = artist_key("art-profile", "Artist")
        artist = ArtistEnrichment(
            artist_key=akey,
            device_profile_key="art-profile",
            artist_name_exact="Artist",
            musicbrainz_artist_id="artist-id",
            sort_name="Artist, The",
            biography="Local note",
            source="local",
            confidence=0.5,
        )
        self.assertEqual(
            store.upsert_artist_enrichment(artist).musicbrainz_artist_id,
            "artist-id",
        )
        self.assertEqual(
            store.get_artist_enrichment(akey).sort_name, "Artist, The",
        )
        with self.assertRaises(ValueError):
            store.upsert_album_enrichment(
                AlbumEnrichment(
                    album_key=key,
                    device_profile_key="art-profile",
                    album_name_exact="Unique Album",
                    release_year=99,
                )
            )
        with self.assertRaises(ValueError):
            store.upsert_artist_enrichment(
                ArtistEnrichment(
                    artist_key=akey,
                    device_profile_key="art-profile",
                    artist_name_exact="Artist",
                    confidence=1.5,
                )
            )

    def test_application_id_protection_and_unrelated_sqlite(self):
        library_path = self.directory / "catalogue.sqlite"
        library = LibraryStore(library_path).open()
        library.close()
        before = hashlib.sha256(library_path.read_bytes()).hexdigest()
        with self.assertRaises(Exception):
            ArtworkStore(library_path, self.art_dir).open()
        self.assertEqual(
            hashlib.sha256(library_path.read_bytes()).hexdigest(), before,
        )
        unrelated = self.directory / "unrelated.sqlite"
        connection = sqlite3.connect(str(unrelated))
        try:
            connection.execute("CREATE TABLE other (id INTEGER)")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(Exception):
            ArtworkStore(unrelated, self.art_dir).open()

    def test_export_protection(self):
        catalogue = self.directory / "catalogue.sqlite"
        store = ArtworkStore(
            self.db_path, self.art_dir, protected_paths=(catalogue,),
        )
        self.addCleanup(store.close)
        store.open()
        self.assertTrue(store.is_export_protected(catalogue))
        self.assertTrue(store.is_export_protected(self.art_dir / "asset.png"))
        path = self.directory / "cover.png"
        path.write_bytes(image_bytes("PNG"))
        result = store.import_album_artwork(
            device_profile_key="art-profile",
            album_name_exact="Protected",
            image_path=path,
        )
        self.assertTrue(store.is_export_protected(result.asset.stored_path))
        self.assertTrue(store.is_export_protected(result.asset.thumbnail_path))

    def test_pillow_dependency_is_required_for_import(self):
        data = image_bytes("PNG")
        with mock.patch.dict(sys.modules, {"PIL": None, "PIL.Image": None}):
            with self.assertRaises(ArtworkDependencyError):
                inspect_image(data)

    def test_core_playback_does_not_import_pillow(self):
        result = subprocess.run(
            [sys.executable, "-c",
             "import sys, streamsr11.service; "
             "assert 'PIL' not in sys.modules"],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class ArtworkCatalogueTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.database = self.directory / "catalogue.sqlite"
        self.art_db = self.directory / "artwork.sqlite"
        self.art_dir = self.directory / "artwork"
        self.library = MusicLibrary(self.database)
        self.library.import_catalogue(catalogue_snapshot())
        self.library.close()
        self.jpeg = self.directory / "cover.jpg"
        self.jpeg.write_bytes(image_bytes("JPEG", (1000, 800)))
        self.png = self.directory / "cover.png"
        self.png.write_bytes(image_bytes("PNG", (10, 10)))

    def cli(self, *arguments, database=None):
        return run_cli(
            *arguments,
            "--database", str(database or self.database),
            "--artwork-db", str(self.art_db),
            "--artwork-dir", str(self.art_dir),
        )

    def catalogue_hash(self, path=None):
        return hashlib.sha256((path or self.database).read_bytes()).hexdigest()

    def test_albums_and_report(self):
        code, out, err = self.cli("albums")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(len(payload["albums"]), 3)
        self.assertEqual(
            sum(1 for album in payload["albums"] if album["ambiguous"]), 2,
        )
        self.assertFalse(any(album["has_artwork"] for album in payload["albums"]))
        code, out, err = self.cli("report")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["total_albums"], 3)
        self.assertEqual(report["with_artwork"], 0)
        self.assertEqual(report["without_artwork"], 3)
        self.assertEqual(report["ambiguous_albums"], 2)

    def test_import_get_and_report_without_catalogue_write(self):
        before = self.catalogue_hash()
        code, out, err = self.cli(
            "import", "--album-name", "Unique Album", "--image", str(self.jpeg),
        )
        self.assertEqual(code, 0, err)
        imported = json.loads(out)
        self.assertTrue(imported["thumbnail_generated"])
        self.assertEqual(
            (imported["artwork"]["thumbnail_width"],
             imported["artwork"]["thumbnail_height"]),
            (512, 410),
        )
        self.assertEqual(imported["album_name"], "Unique Album")
        code, out, err = self.cli(
            "get", "--album-name", "Unique Album",
            "--output", str(self.directory / "retrieved.jpg"),
        )
        self.assertEqual(code, 0, err)
        retrieved = self.directory / "retrieved.jpg"
        self.assertEqual(retrieved.read_bytes(), self.jpeg.read_bytes())
        code, out, err = self.cli("report")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["with_artwork"], 1)
        self.assertEqual(report["without_artwork"], 2)
        self.assertEqual(self.catalogue_hash(), before)

    def test_get_thumbnail_uses_real_pillow(self):
        code, out, err = self.cli(
            "import", "--album-name", "Unique Album", "--image", str(self.jpeg),
        )
        self.assertEqual(code, 0, err)
        imported = json.loads(out)
        code, out, err = self.cli(
            "get", "--album-name", "Unique Album",
            "--output", str(self.directory / "thumb.jpg"), "--thumbnail",
        )
        self.assertEqual(code, 0, err)
        thumbnail = (self.directory / "thumb.jpg").read_bytes()
        self.assertEqual(
            hashlib.sha256(thumbnail).hexdigest(),
            imported["artwork"]["thumbnail_sha256"],
        )
        info = inspect_image(thumbnail)
        self.assertEqual((info.width, info.height), (512, 410))

    def test_album_id_selection(self):
        store = LibraryStore.open_read_only(self.database)
        try:
            query = LibraryQuery(store, device_profile_key="art-profile")
            unique = query.find_albums("Unique Album")[0]
            shared = query.find_albums("Shared Album")[0]
        finally:
            store.close()
        code, out, err = self.cli(
            "import", "--album-id", str(unique.id), "--image", str(self.jpeg),
        )
        self.assertEqual(code, 0, err)
        code, out, err = self.cli(
            "get", "--album-id", str(unique.id),
            "--output", str(self.directory / "by-id.jpg"),
        )
        self.assertEqual(code, 0, err)
        code, out, err = self.cli(
            "import", "--album-id", str(shared.id), "--image", str(self.png),
        )
        self.assertEqual(code, 2)
        self.assertIn("ambiguous", err)

    def test_ambiguous_album_artwork_is_refused(self):
        code, out, err = self.cli(
            "import", "--album-name", "Shared Album", "--image", str(self.png),
        )
        self.assertEqual(code, 2)
        self.assertIn("ambiguous", err)
        self.assertFalse(self.art_db.exists())

    def test_missing_artwork_get_fails(self):
        code, out, err = self.cli(
            "get", "--album-name", "Unique Album",
            "--output", str(self.directory / "missing.png"),
        )
        self.assertEqual(code, 2)
        self.assertIn("no artwork", err)

    def test_existing_output_requires_force(self):
        code, out, err = self.cli(
            "import", "--album-name", "Unique Album", "--image", str(self.jpeg),
        )
        self.assertEqual(code, 0, err)
        output = self.directory / "existing.jpg"
        output.write_bytes(b"keep-me")
        code, out, err = self.cli(
            "get", "--album-name", "Unique Album", "--output", str(output),
        )
        self.assertEqual(code, 2)
        self.assertEqual(output.read_bytes(), b"keep-me")
        code, out, err = self.cli(
            "get", "--album-name", "Unique Album", "--output", str(output),
            "--force",
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(output.read_bytes(), self.jpeg.read_bytes())

    def test_get_refuses_catalogue_artwork_db_and_cache_paths(self):
        code, out, err = self.cli(
            "import", "--album-name", "Unique Album", "--image", str(self.jpeg),
        )
        self.assertEqual(code, 0, err)
        imported = json.loads(out)
        catalogue_before = self.catalogue_hash()
        art_db_before = hashlib.sha256(self.art_db.read_bytes()).hexdigest()
        asset_path = Path(imported["artwork"]["stored_path"])
        asset_before = hashlib.sha256(asset_path.read_bytes()).hexdigest()
        for target, before, label in (
            (self.database, catalogue_before, "catalogue"),
            (self.art_db, art_db_before, "artwork database"),
            (asset_path, asset_before, "cache asset"),
        ):
            with self.subTest(target=label):
                code, out, err = self.cli(
                    "get", "--album-name", "Unique Album",
                    "--output", str(target), "--force",
                )
                self.assertEqual(code, 2)
                self.assertIn("refusing", err)
                self.assertEqual(
                    hashlib.sha256(target.read_bytes()).hexdigest(), before,
                )

    def test_get_refuses_symlink_alias_to_catalogue(self):
        code, out, err = self.cli(
            "import", "--album-name", "Unique Album", "--image", str(self.jpeg),
        )
        self.assertEqual(code, 0, err)
        alias = self.directory / "alias.sqlite"
        alias.symlink_to(self.database)
        before = self.catalogue_hash()
        code, out, err = self.cli(
            "get", "--album-name", "Unique Album",
            "--output", str(alias), "--force",
        )
        self.assertEqual(code, 2)
        self.assertIn("refusing", err)
        self.assertEqual(self.catalogue_hash(), before)

    def test_artwork_db_path_cannot_be_catalogue(self):
        before = self.catalogue_hash()
        code, out, err = run_cli(
            "import", "--database", str(self.database),
            "--artwork-db", str(self.database),
            "--artwork-dir", str(self.art_dir),
            "--album-name", "Unique Album", "--image", str(self.jpeg),
        )
        self.assertEqual(code, 2)
        self.assertIn("artwork database cannot be the catalogue", err)
        self.assertEqual(self.catalogue_hash(), before)

    def test_identity_survives_unchanged_refresh(self):
        code, out, err = self.cli(
            "import", "--album-name", "Unique Album", "--image", str(self.jpeg),
        )
        self.assertEqual(code, 0, err)
        library = MusicLibrary(self.database)
        try:
            library.import_catalogue(catalogue_snapshot())
        finally:
            library.close()
        code, out, err = self.cli(
            "get", "--album-name", "Unique Album",
            "--output", str(self.directory / "unchanged.jpg"),
        )
        self.assertEqual(code, 0, err)

    def test_same_name_replacement_requires_reassociation(self):
        code, out, err = self.cli(
            "import", "--album-name", "Unique Album", "--image", str(self.jpeg),
        )
        self.assertEqual(code, 0, err)
        library = MusicLibrary(self.database)
        try:
            library.import_catalogue(catalogue_snapshot(
                track_title="Track 2", artist="Other Artist",
            ))
        finally:
            library.close()
        code, out, err = self.cli(
            "get", "--album-name", "Unique Album",
            "--output", str(self.directory / "replaced.jpg"),
        )
        self.assertEqual(code, 2)
        self.assertIn("no artwork", err)
        code, out, err = self.cli("report")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["orphaned_artwork_associations"], 1)
        code, out, err = self.cli(
            "import", "--album-name", "Unique Album", "--image", str(self.png),
        )
        self.assertEqual(code, 0, err)
        code, out, err = self.cli(
            "get", "--album-name", "Unique Album",
            "--output", str(self.directory / "reassociated.png"),
        )
        self.assertEqual(code, 0, err)

    def test_compilation_album_identity(self):
        compilation_db = self.directory / "compilation.sqlite"
        library = MusicLibrary(compilation_db)
        try:
            library.import_catalogue(catalogue_snapshot(
                album_names=("Compilation",),
                tracks_by_album={
                    "Compilation": [
                        ("Track A", "Artist A"),
                        ("Track B", "Artist B"),
                    ],
                },
            ))
        finally:
            library.close()
        art_db = self.directory / "compilation-artwork.sqlite"
        art_dir = self.directory / "compilation-artwork"
        args = (
            "--database", str(compilation_db),
            "--artwork-db", str(art_db),
            "--artwork-dir", str(art_dir),
        )
        code, out, err = run_cli(
            "import", *args, "--album-name", "Compilation",
            "--image", str(self.jpeg),
        )
        self.assertEqual(code, 0, err)
        library = MusicLibrary(compilation_db)
        try:
            library.import_catalogue(catalogue_snapshot(
                album_names=("Compilation",),
                tracks_by_album={
                    "Compilation": [
                        ("Track A", "Artist A"),
                        ("Track B", "Artist B"),
                    ],
                },
            ))
        finally:
            library.close()
        code, out, err = run_cli(
            "get", *args, "--album-name", "Compilation",
            "--output", str(self.directory / "compilation.jpg"),
        )
        self.assertEqual(code, 0, err)
        library = MusicLibrary(compilation_db)
        try:
            library.import_catalogue(catalogue_snapshot(
                album_names=("Compilation",),
                tracks_by_album={
                    "Compilation": [
                        ("Track A", "Artist A"),
                        ("Track C", "Artist C"),
                    ],
                },
            ))
        finally:
            library.close()
        code, out, err = run_cli(
            "get", *args, "--album-name", "Compilation",
            "--output", str(self.directory / "compilation-changed.jpg"),
        )
        self.assertEqual(code, 2)
        self.assertIn("no artwork", err)

    def test_invalid_image_cli_is_concise(self):
        bad = self.directory / "bad.bin"
        bad.write_bytes(b"not an image")
        code, out, err = self.cli(
            "import", "--album-name", "Unique Album", "--image", str(bad),
        )
        self.assertEqual(code, 2)
        self.assertIn("artwork demo failed", err)
        self.assertNotIn("Traceback", err)

    def test_artwork_database_is_separate_from_catalogue(self):
        self.cli(
            "import", "--album-name", "Unique Album", "--image", str(self.jpeg),
        )
        connection = sqlite3.connect(str(self.database))
        try:
            tables = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        finally:
            connection.close()
        self.assertNotIn("artwork_assets", tables)
        self.assertNotIn("album_enrichment", tables)
        self.assertTrue(self.art_db.exists())


if __name__ == "__main__":
    unittest.main()
