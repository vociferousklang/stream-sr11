"""Offline tests for bulk local artwork import and sidecar protection."""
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
import unicodedata
import unittest
from unittest import mock

from mutagen.flac import FLAC, Picture
from mutagen.id3 import ID3, APIC, TALB, TPE1, TPE2, TIT2

from tests.test_artwork import catalogue_snapshot, image_bytes
from tools import artwork_demo as demo
from tools import artwork_import as bulk_cli
from streamsr11.artwork import (
    ArtworkDependencyError,
    ArtworkStore,
    sqlite_sidecar_paths,
)
from streamsr11.artwork_import import (
    find_folder_artwork,
    read_audio_tags,
    scan_music_directory,
    select_artwork,
)
from streamsr11.library_engine import MusicLibrary
from streamsr11.library_query import LibraryQuery
from streamsr11.library_store import LibraryStore


def minimal_flac_bytes():
    head = struct.pack(">HH", 4096, 4096) + b"\x00\x00\x00" + b"\x00\x00\x00"
    value = (44100 << 44) | (1 << 41) | (15 << 36) | 0
    streaminfo = head + value.to_bytes(8, "big") + b"\x00" * 16
    return b"fLaC" + bytes([0x80, 0, 0, 34]) + streaminfo


def write_flac(path, *, album=None, albumartist=None, artist=None, title=None,
               pictures=()):
    path = Path(path)
    path.write_bytes(minimal_flac_bytes())
    audio = FLAC(path)
    if album:
        audio["album"] = album
    if albumartist:
        audio["albumartist"] = albumartist
    if artist:
        audio["artist"] = artist
    if title:
        audio["title"] = title
    for data, mime, picture_type in pictures:
        picture = Picture()
        picture.type = picture_type
        picture.mime = mime
        picture.data = data
        audio.add_picture(picture)
    audio.save()
    return path


def write_mp3(path, *, album=None, albumartist=None, artist=None, title=None,
              pictures=()):
    path = Path(path)
    path.write_bytes(b"")
    tags = ID3()
    if album:
        tags.add(TALB(encoding=3, text=[album]))
    if albumartist:
        tags.add(TPE2(encoding=3, text=[albumartist]))
    if artist:
        tags.add(TPE1(encoding=3, text=[artist]))
    if title:
        tags.add(TIT2(encoding=3, text=[title]))
    for data, mime, picture_type in pictures:
        tags.add(APIC(encoding=3, mime=mime, type=picture_type,
                      desc="Cover", data=data))
    tags.save(path)
    return path


def tree_snapshot(root):
    root = Path(root)
    files = {}
    directories = set()
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        if path.is_dir():
            directories.add(relative)
        elif path.is_file():
            files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files, directories


def artwork_state(root):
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


def run_bulk(*arguments):
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = bulk_cli.main(list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


def run_demo(*arguments):
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = demo.main(list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


class BulkImportBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.database = self.directory / "catalogue.sqlite"
        self.art_db = self.directory / "artwork.sqlite"
        self.art_dir = self.directory / "artwork"
        self.music = self.directory / "music"
        self.music.mkdir()
        self.library = MusicLibrary(self.database)
        self.library.import_catalogue(catalogue_snapshot())
        self.library.close()

    def cli(self, *arguments, apply=False):
        extra = ["--apply"] if apply else []
        return run_bulk(
            "--music-dir", str(self.music),
            "--database", str(self.database),
            "--artwork-db", str(self.art_db),
            "--artwork-dir", str(self.art_dir),
            *arguments, *extra,
        )

    def query(self):
        store = LibraryStore.open_read_only(self.database)
        self.addCleanup(store.close)
        return LibraryQuery(store, device_profile_key="art-profile")

    def open_store(self):
        store = ArtworkStore(self.art_db, self.art_dir)
        self.addCleanup(store.close)
        return store.open()

    def _artwork_state(self):
        state = {}
        for path in (
            self.art_db,
            Path(str(self.art_db) + "-wal"),
            Path(str(self.art_db) + "-shm"),
            Path(str(self.art_db) + "-journal"),
        ):
            if path.exists():
                state[path.name] = (
                    path.stat().st_size,
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                    path.stat().st_mode & 0o777,
                    path.stat().st_mtime_ns,
                )
        if self.art_dir.exists():
            for path in sorted(self.art_dir.rglob("*")):
                relative = "artwork/" + str(path.relative_to(self.art_dir))
                if path.is_dir():
                    state[relative + "/"] = (path.stat().st_mode & 0o777,)
                else:
                    state[relative] = (
                        path.stat().st_size,
                        hashlib.sha256(path.read_bytes()).hexdigest(),
                        path.stat().st_mode & 0o777,
                        path.stat().st_mtime_ns,
                    )
        return state

    def _multi_disc_catalogue(self):
        database = self.directory / "multi-disc.sqlite"
        library = MusicLibrary(database)
        try:
            library.import_catalogue(catalogue_snapshot(
                album_names=("Unique Album",),
                tracks_by_album={
                    "Unique Album": [
                        ("Track 1", "Artist"),
                        ("Track 2", "Artist"),
                    ],
                },
            ))
        finally:
            library.close()
        return database


class ScanTests(BulkImportBase):
    def test_scan_flac_embedded_front_cover(self):
        cover = image_bytes("PNG", (40, 30))
        path = write_flac(
            self.music / "one.flac", album="Unique Album",
            albumartist="Artist", artist="Artist", title="Track 1",
            pictures=[(cover, "image/png", 3)],
        )
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        scan = scan_music_directory(self.music)
        self.assertEqual(len(scan.candidates), 1)
        candidate = scan.candidates[0]
        self.assertEqual(candidate.album_name, "Unique Album")
        self.assertEqual(candidate.album_artists, ("Artist",))
        self.assertEqual(candidate.track_titles, ("Track 1",))
        self.assertEqual(len(candidate.embedded_pictures), 1)
        selection = select_artwork(candidate)
        self.assertTrue(selection.embedded_found)
        self.assertEqual(selection.choice.kind, "embedded")
        self.assertEqual(selection.choice.media_type, "image/png")
        self.assertEqual(selection.choice.provenance, "embedded-front-cover")
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_scan_mp3_apic(self):
        cover = image_bytes("JPEG", (40, 30))
        path = write_mp3(
            self.music / "one.mp3", album="Unique Album",
            albumartist="Artist", artist="Artist", title="Track 1",
            pictures=[(cover, "image/jpeg", 3)],
        )
        tags = read_audio_tags(path)
        self.assertEqual(tags.album, "Unique Album")
        self.assertEqual(len(tags.pictures), 1)
        self.assertEqual(tags.pictures[0].kind, "front")
        selection = select_artwork(scan_music_directory(self.music).candidates[0])
        self.assertEqual(selection.choice.kind, "embedded")
        self.assertEqual(selection.choice.media_type, "image/jpeg")

    def test_folder_artwork_priority_and_png(self):
        write_flac(self.music / "one.flac", album="Unique Album",
                   artist="Artist", title="Track 1")
        cover = image_bytes("PNG", (30, 30))
        (self.music / "folder.jpg").write_bytes(cover)
        (self.music / "cover.png").write_bytes(cover)
        files = find_folder_artwork(self.music)
        self.assertEqual([path.name for path in files], ["cover.png", "folder.jpg"])
        selection = select_artwork(scan_music_directory(self.music).candidates[0])
        self.assertFalse(selection.embedded_found)
        self.assertTrue(selection.folder_found)
        self.assertEqual(selection.choice.original_name, "cover.png")
        self.assertEqual(selection.choice.provenance, "folder-artwork")

    def test_conflicting_folder_artwork(self):
        write_flac(self.music / "one.flac", album="Unique Album",
                   artist="Artist", title="Track 1")
        (self.music / "cover.png").write_bytes(
            image_bytes("PNG", (10, 10), (255, 0, 0))
        )
        (self.music / "front.jpg").write_bytes(
            image_bytes("JPEG", (10, 10), (0, 255, 0))
        )
        selection = select_artwork(scan_music_directory(self.music).candidates[0])
        self.assertIsNone(selection.choice)
        self.assertIn("conflicting folder", selection.conflict)

    def test_conflicting_embedded_artwork(self):
        write_flac(self.music / "a.flac", album="Unique Album",
                   artist="Artist", title="Track 1",
                   pictures=[(image_bytes("PNG", (10, 10), (255, 0, 0)),
                              "image/png", 3)])
        write_flac(self.music / "b.flac", album="Unique Album",
                   artist="Artist", title="Track 1",
                   pictures=[(image_bytes("PNG", (10, 10), (0, 255, 0)),
                              "image/png", 3)])
        candidate = scan_music_directory(self.music).candidates[0]
        selection = select_artwork(candidate)
        self.assertIsNone(selection.choice)
        self.assertIn("conflicting embedded", selection.conflict)

    def test_invalid_embedded_image(self):
        write_flac(self.music / "a.flac", album="Unique Album",
                   artist="Artist", title="Track 1",
                   pictures=[(b"not an image", "image/png", 3)])
        candidate = scan_music_directory(self.music).candidates[0]
        selection = select_artwork(candidate)
        self.assertIsNone(selection.choice)
        self.assertIn("embedded artwork", selection.invalid)

    def test_unsupported_audio_reported(self):
        (self.music / "one.m4a").write_bytes(b"not audio")
        scan = scan_music_directory(self.music)
        self.assertEqual(scan.candidates, ())
        self.assertEqual(len(scan.unsupported_files), 1)


class BulkImportTests(BulkImportBase):
    def test_dry_run_performs_no_writes(self):
        cover = image_bytes("PNG", (40, 30))
        write_flac(self.music / "one.flac", album="Unique Album",
                   albumartist="Artist", artist="Artist", title="Track 1",
                   pictures=[(cover, "image/png", 3)])
        before = tree_snapshot(self.music)
        code, out, err = self.cli()
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["albums_scanned"], 1)
        self.assertEqual(report["matched_albums"], 1)
        self.assertEqual(report["eligible_albums"], 1)
        self.assertEqual(report["imported_albums"], 0)
        self.assertFalse(self.art_db.exists())
        self.assertFalse(self.art_dir.exists())
        self.assertEqual(tree_snapshot(self.music), before)

    def test_dry_run_existing_store_is_read_only(self):
        write_flac(self.music / "one.flac", album="Unique Album",
                   albumartist="Artist", artist="Artist", title="Track 1",
                   pictures=[(image_bytes("PNG", (20, 20)), "image/png", 3)])
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        before = self._artwork_state()
        code, out, err = self.cli()
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["preserved_albums"], 1)
        self.assertEqual(report["eligible_albums"], 0)
        self.assertEqual(self._artwork_state(), before)

    def test_dry_run_old_schema_reports_migration(self):
        write_flac(self.music / "one.flac", album="Unique Album",
                   albumartist="Artist", artist="Artist", title="Track 1",
                   pictures=[(image_bytes("PNG", (20, 20)), "image/png", 3)])
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        connection = sqlite3.connect(str(self.art_db))
        try:
            connection.execute("PRAGMA user_version = 1")
            connection.commit()
        finally:
            connection.close()
        before = self._artwork_state()
        code, out, err = self.cli()
        self.assertEqual(code, 2)
        self.assertIn("requires migration", err)
        self.assertEqual(self._artwork_state(), before)
        connection = sqlite3.connect(str(self.art_db))
        try:
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone()[0], 1,
            )
        finally:
            connection.close()

    def test_apply_imports_embedded_artwork_and_preserves_source(self):
        cover = image_bytes("JPEG", (1000, 800))
        write_flac(self.music / "one.flac", album="Unique Album",
                   albumartist="Artist", artist="Artist", title="Track 1",
                   pictures=[(cover, "image/jpeg", 3)])
        before = tree_snapshot(self.music)
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertFalse(report["dry_run"])
        self.assertEqual(report["imported_albums"], 1)
        self.assertEqual(report["coverage"]["with_artwork"], 1)
        self.assertEqual(report["coverage"]["coverage_percent"], 33.3)
        self.assertEqual(tree_snapshot(self.music), before)

        query = self.query()
        album = query.find_albums("Unique Album")[0]
        identity = query.album_identity(album.id)
        store = self.open_store()
        asset = store.get_album_artwork(
            device_profile_key="art-profile", album_name_exact=album.name,
            album_identity=identity.key,
        )
        self.assertIsNotNone(asset)
        self.assertEqual(asset.sha256, hashlib.sha256(cover).hexdigest())
        self.assertEqual(store.read_asset_bytes(asset), cover)
        self.assertEqual((asset.thumbnail_width, asset.thumbnail_height),
                         (512, 410))

    def test_folder_artwork_imported(self):
        write_flac(self.music / "one.flac", album="Unique Album",
                   artist="Artist", title="Track 1")
        cover = image_bytes("PNG", (50, 40))
        (self.music / "cover.png").write_bytes(cover)
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["folder_artwork_found"], 1)
        self.assertEqual(report["imported_albums"], 1)
        entry = report["albums"][0]
        self.assertEqual(entry["artwork_source"], "folder")
        self.assertEqual(entry["artwork"]["sha256"],
                         hashlib.sha256(cover).hexdigest())

    def test_two_disc_folders_identical_embedded_cover_imported_once(self):
        database = self._multi_disc_catalogue()
        art_db = self.directory / "multi-art.sqlite"
        art_dir = self.directory / "multi-art"
        cover = image_bytes("PNG", (40, 30))
        for disc, title in (("CD1", "Track 1"), ("CD2", "Track 2")):
            folder = self.music / "Album" / disc
            folder.mkdir(parents=True)
            write_flac(
                folder / f"{disc}.flac", album="Unique Album",
                artist="Artist", title=title,
                pictures=[(cover, "image/png", 3)],
            )
        arguments = (
            "--music-dir", str(self.music), "--database", str(database),
            "--artwork-db", str(art_db), "--artwork-dir", str(art_dir),
        )
        code, out, err = run_bulk(*arguments)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["albums_scanned"], 2)
        self.assertEqual(report["matched_albums"], 1)
        self.assertEqual(report["matched_candidates"], 2)
        self.assertEqual(report["eligible_albums"], 1)
        self.assertEqual(report["imported_albums"], 0)
        self.assertEqual(report["projected_with_artwork"], 1)
        self.assertEqual(report["conflicting_artwork"], [])

        code, out, err = run_bulk(*arguments, "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["imported_albums"], 1)
        self.assertEqual(report["coverage"]["with_artwork"], 1)
        self.assertEqual(
            sorted(entry["status"] for entry in report["albums"]),
            ["duplicate_artwork", "imported"],
        )
        store = ArtworkStore(art_db, art_dir).open()
        try:
            self.assertEqual(len(store.list_album_artwork()), 1)
            self.assertEqual(
                store.connection.execute(
                    "SELECT COUNT(*) FROM artwork_assets"
                ).fetchone()[0],
                1,
            )
        finally:
            store.close()

    def test_two_disc_folders_conflicting_covers_reported(self):
        database = self._multi_disc_catalogue()
        art_db = self.directory / "multi-art.sqlite"
        art_dir = self.directory / "multi-art"
        for disc, title, colour in (
            ("CD1", "Track 1", (255, 0, 0)),
            ("CD2", "Track 2", (0, 255, 0)),
        ):
            folder = self.music / "Album" / disc
            folder.mkdir(parents=True)
            write_flac(
                folder / f"{disc}.flac", album="Unique Album",
                artist="Artist", title=title,
            )
            (folder / "cover.png").write_bytes(
                image_bytes("PNG", (20, 20), colour)
            )
        arguments = (
            "--music-dir", str(self.music), "--database", str(database),
            "--artwork-db", str(art_db), "--artwork-dir", str(art_dir),
        )
        code, out, err = run_bulk(*arguments)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["matched_albums"], 1)
        self.assertEqual(report["imported_albums"], 0)
        self.assertEqual(len(report["conflicting_artwork"]), 1)
        conflict = report["conflicting_artwork"][0]
        self.assertEqual(len(conflict["directories"]), 2)
        self.assertEqual(len(conflict["hashes"]), 2)
        self.assertTrue(
            all(entry["status"] == "conflict" for entry in report["albums"])
        )

        code, out, err = run_bulk(*arguments, "--apply")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["imported_albums"], 0)
        self.assertEqual(len(report["conflicting_artwork"]), 1)
        store = ArtworkStore(art_db, art_dir).open_read_only()
        try:
            self.assertEqual(store.list_album_artwork(), ())
        finally:
            store.close()

    def test_two_disc_folders_existing_artwork_preserved(self):
        database = self._multi_disc_catalogue()
        library = LibraryStore.open_read_only(database)
        try:
            query = LibraryQuery(library, device_profile_key="art-profile")
            album = query.find_albums("Unique Album")[0]
            identity = query.album_identity(album.id)
        finally:
            library.close()
        art_db = self.directory / "multi-art.sqlite"
        art_dir = self.directory / "multi-art"
        user_cover = image_bytes("PNG", (12, 12), (1, 2, 3))
        user_path = self.directory / "user.png"
        user_path.write_bytes(user_cover)
        artwork = ArtworkStore(art_db, art_dir).open()
        try:
            artwork.import_album_artwork(
                device_profile_key="art-profile",
                album_name_exact=album.name,
                album_identity=identity.key,
                image_path=user_path,
            )
        finally:
            artwork.close()
        for disc, title in (("CD1", "Track 1"), ("CD2", "Track 2")):
            folder = self.music / "Album" / disc
            folder.mkdir(parents=True)
            write_flac(
                folder / f"{disc}.flac", album="Unique Album",
                artist="Artist", title=title,
                pictures=[(image_bytes("PNG", (20, 20), (9, 9, 9)),
                           "image/png", 3)],
            )
        code, out, err = run_bulk(
            "--music-dir", str(self.music), "--database", str(database),
            "--artwork-db", str(art_db), "--artwork-dir", str(art_dir),
            "--apply",
        )
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["preserved_albums"], 1)
        self.assertEqual(report["imported_albums"], 0)
        artwork = ArtworkStore(art_db, art_dir).open_read_only()
        try:
            current = artwork.get_album_artwork(
                device_profile_key="art-profile",
                album_name_exact=album.name,
                album_identity=identity.key,
            )
        finally:
            artwork.close()
        self.assertEqual(
            current.sha256, hashlib.sha256(user_cover).hexdigest(),
        )

    def test_existing_user_artwork_preserved(self):
        query = self.query()
        album = query.find_albums("Unique Album")[0]
        identity = query.album_identity(album.id)
        store = self.open_store()
        user_cover = image_bytes("PNG", (12, 12), (1, 2, 3))
        user_path = self.directory / "user.png"
        user_path.write_bytes(user_cover)
        store.import_album_artwork(
            device_profile_key="art-profile", album_name_exact=album.name,
            album_identity=identity.key, image_path=user_path,
        )
        write_flac(self.music / "one.flac", album="Unique Album",
                   albumartist="Artist", artist="Artist", title="Track 1",
                   pictures=[(image_bytes("PNG", (20, 20), (9, 9, 9)),
                              "image/png", 3)])
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["preserved_albums"], 1)
        self.assertEqual(report["imported_albums"], 0)
        current = store.get_album_artwork(
            device_profile_key="art-profile", album_name_exact=album.name,
            album_identity=identity.key,
        )
        self.assertEqual(current.sha256, hashlib.sha256(user_cover).hexdigest())

    def test_repeated_import_is_idempotent(self):
        write_flac(self.music / "one.flac", album="Unique Album",
                   albumartist="Artist", artist="Artist", title="Track 1",
                   pictures=[(image_bytes("PNG", (20, 20)), "image/png", 3)])
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["imported_albums"], 0)
        self.assertEqual(report["preserved_albums"], 1)
        store = self.open_store()
        count = store.connection.execute(
            "SELECT COUNT(*) FROM artwork_assets"
        ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_ambiguous_album_skipped(self):
        write_flac(self.music / "one.flac", album="Shared Album",
                   albumartist="Artist", artist="Artist", title="Track 1",
                   pictures=[(image_bytes("PNG", (10, 10)), "image/png", 3)])
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["imported_albums"], 0)
        self.assertEqual(len(report["ambiguous_albums"]), 1)

    def test_unmatched_album_skipped(self):
        write_flac(self.music / "one.flac", album="Not In Catalogue",
                   albumartist="Artist", artist="Artist", title="Track 1",
                   pictures=[(image_bytes("PNG", (10, 10)), "image/png", 3)])
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["imported_albums"], 0)
        self.assertEqual(len(report["unmatched_albums"]), 1)

    def test_insufficient_metadata_skipped(self):
        write_flac(self.music / "one.flac", album="Unique Album",
                   pictures=[(image_bytes("PNG", (10, 10)), "image/png", 3)])
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["imported_albums"], 0)
        self.assertEqual(len(report["insufficient_metadata"]), 1)

    def test_conflicting_artwork_reported(self):
        write_flac(self.music / "a.flac", album="Unique Album",
                   artist="Artist", title="Track 1",
                   pictures=[(image_bytes("PNG", (10, 10), (255, 0, 0)),
                              "image/png", 3)])
        write_flac(self.music / "b.flac", album="Unique Album",
                   artist="Artist", title="Track 1",
                   pictures=[(image_bytes("PNG", (10, 10), (0, 255, 0)),
                              "image/png", 3)])
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["imported_albums"], 0)
        self.assertEqual(len(report["conflicting_artwork"]), 1)

    def test_invalid_image_reported(self):
        write_flac(self.music / "a.flac", album="Unique Album",
                   artist="Artist", title="Track 1",
                   pictures=[(b"not an image", "image/png", 3)])
        code, out, err = self.cli(apply=True)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["imported_albums"], 0)
        self.assertEqual(len(report["invalid_images"]), 1)

    def test_compilation_album_matched(self):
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
        write_flac(self.music / "a.flac", album="Compilation",
                   artist="Artist A", title="Track A",
                   pictures=[(image_bytes("PNG", (10, 10)), "image/png", 3)])
        write_flac(self.music / "b.flac", album="Compilation",
                   artist="Artist B", title="Track B")
        code, out, err = run_bulk(
            "--music-dir", str(self.music), "--database", str(compilation_db),
            "--artwork-db", str(self.directory / "comp-art.sqlite"),
            "--artwork-dir", str(self.directory / "comp-art"), "--apply",
        )
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["matched_albums"], 1)
        self.assertEqual(report["imported_albums"], 1)

    def test_unicode_metadata_matched(self):
        unicode_db = self.directory / "unicode.sqlite"
        album_nfc = unicodedata.normalize("NFC", "Café del Mar")
        artist_nfc = unicodedata.normalize("NFC", "Fjörd")
        library = MusicLibrary(unicode_db)
        try:
            library.import_catalogue(catalogue_snapshot(
                album_names=(album_nfc,),
                tracks_by_album={album_nfc: [("Jóga", artist_nfc)]},
            ))
        finally:
            library.close()
        write_flac(
            self.music / "one.flac",
            album=unicodedata.normalize("NFD", album_nfc),
            albumartist=unicodedata.normalize("NFD", artist_nfc),
            artist=unicodedata.normalize("NFD", artist_nfc),
            title=unicodedata.normalize("NFD", "Jóga"),
            pictures=[(image_bytes("PNG", (10, 10)), "image/png", 3)],
        )
        code, out, err = run_bulk(
            "--music-dir", str(self.music), "--database", str(unicode_db),
            "--artwork-db", str(self.directory / "unicode-art.sqlite"),
            "--artwork-dir", str(self.directory / "unicode-art"), "--apply",
        )
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["matched_albums"], 1)
        self.assertEqual(report["imported_albums"], 1)

    def test_music_directory_cannot_hold_artwork_cache(self):
        write_flac(self.music / "one.flac", album="Unique Album",
                   artist="Artist", title="Track 1")
        code, out, err = run_bulk(
            "--music-dir", str(self.music), "--database", str(self.database),
            "--artwork-db", str(self.music / "art.sqlite"),
            "--artwork-dir", str(self.music / "art"),
        )
        self.assertEqual(code, 2)
        self.assertIn("must not be inside the music directory", err)

    def test_mutagen_dependency_is_required(self):
        path = write_flac(self.music / "one.flac", album="Unique Album")
        with mock.patch.dict(sys.modules, {
            "mutagen": None, "mutagen.flac": None, "mutagen.id3": None,
        }):
            with self.assertRaises(ArtworkDependencyError):
                read_audio_tags(path)

    def test_core_playback_does_not_import_artwork_dependencies(self):
        result = subprocess.run(
            [sys.executable, "-c",
             "import sys, streamsr11.service; "
             "assert 'PIL' not in sys.modules; "
             "assert 'mutagen' not in sys.modules"],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class SidecarProtectionTests(BulkImportBase):
    def _import_user_artwork(self):
        image = self.directory / "user.png"
        image.write_bytes(image_bytes("PNG", (10, 10)))
        code, out, err = run_demo(
            "import", "--album-name", "Unique Album", "--image", str(image),
            "--database", str(self.database),
            "--artwork-db", str(self.art_db),
            "--artwork-dir", str(self.art_dir),
        )
        self.assertEqual(code, 0, err)

    def test_export_refuses_active_catalogue_wal_sidecars(self):
        self._import_user_artwork()
        connection = sqlite3.connect(str(self.database))
        self.addCleanup(connection.close)
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA wal_autocheckpoint = 0")
        connection.execute("CREATE TABLE IF NOT EXISTS wal_probe (x INTEGER)")
        connection.execute("INSERT INTO wal_probe VALUES (1)")
        connection.commit()
        wal = Path(str(self.database) + "-wal")
        self.assertTrue(wal.exists())
        before = hashlib.sha256(wal.read_bytes()).hexdigest()
        for sidecar in sqlite_sidecar_paths(self.database):
            code, out, err = run_demo(
                "get", "--album-name", "Unique Album",
                "--output", str(sidecar), "--force",
                "--database", str(self.database),
                "--artwork-db", str(self.art_db),
                "--artwork-dir", str(self.art_dir),
            )
            self.assertEqual(code, 2, sidecar)
            self.assertIn("refusing", err)
        self.assertEqual(hashlib.sha256(wal.read_bytes()).hexdigest(), before)

    def test_export_refuses_resolved_catalogue_wal_through_symlink(self):
        self._import_user_artwork()
        alias = self.directory / "catalogue-alias.sqlite"
        alias.symlink_to(self.database)
        connection = sqlite3.connect(str(self.database))
        self.addCleanup(connection.close)
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA wal_autocheckpoint = 0")
        connection.execute("CREATE TABLE IF NOT EXISTS wal_probe (x INTEGER)")
        connection.execute("INSERT INTO wal_probe VALUES (1)")
        connection.commit()
        wal = Path(str(self.database) + "-wal")
        self.assertTrue(wal.exists())
        before = hashlib.sha256(wal.read_bytes()).hexdigest()
        for sidecar in sqlite_sidecar_paths(self.database):
            code, out, err = run_demo(
                "get", "--album-name", "Unique Album",
                "--output", str(sidecar), "--force",
                "--database", str(alias),
                "--artwork-db", str(self.art_db),
                "--artwork-dir", str(self.art_dir),
            )
            self.assertEqual(code, 2, sidecar)
            self.assertIn("refusing", err)
        self.assertEqual(hashlib.sha256(wal.read_bytes()).hexdigest(), before)

    def test_export_refuses_resolved_artwork_sidecars_through_symlink(self):
        self._import_user_artwork()
        alias = self.directory / "artwork-alias.sqlite"
        alias.symlink_to(self.art_db)
        for sidecar in sqlite_sidecar_paths(self.art_db):
            code, out, err = run_demo(
                "get", "--album-name", "Unique Album",
                "--output", str(sidecar), "--force",
                "--database", str(self.database),
                "--artwork-db", str(alias),
                "--artwork-dir", str(self.art_dir),
            )
            self.assertEqual(code, 2, sidecar)
            self.assertIn("refusing", err)

    def test_hardlinked_catalogue_refused(self):
        self._import_user_artwork()
        alias = self.directory / "catalogue-hardlink.sqlite"
        os.link(self.database, alias)
        code, out, err = run_demo(
            "get", "--album-name", "Unique Album",
            "--output", str(self.directory / "hardlink-out.png"),
            "--database", str(alias),
            "--artwork-db", str(self.art_db),
            "--artwork-dir", str(self.art_dir),
        )
        self.assertEqual(code, 2)
        self.assertIn("hardlinked", err)

    def test_hardlinked_artwork_database_refused_for_write(self):
        self._import_user_artwork()
        alias = self.directory / "artwork-hardlink.sqlite"
        os.link(self.art_db, alias)
        image = self.directory / "other.png"
        image.write_bytes(image_bytes("PNG", (5, 5)))
        code, out, err = run_demo(
            "import", "--album-name", "Unique Album", "--image", str(image),
            "--database", str(self.database),
            "--artwork-db", str(alias),
            "--artwork-dir", str(self.art_dir),
        )
        self.assertEqual(code, 2)
        self.assertIn("hardlinked", err)

    def test_export_refuses_artwork_database_sidecars(self):
        self._import_user_artwork()
        for sidecar in sqlite_sidecar_paths(self.art_db):
            code, out, err = run_demo(
                "get", "--album-name", "Unique Album",
                "--output", str(sidecar), "--force",
                "--database", str(self.database),
                "--artwork-db", str(self.art_db),
                "--artwork-dir", str(self.art_dir),
            )
            self.assertEqual(code, 2, sidecar)
            self.assertIn("refusing", err)

    def test_store_refuses_protected_sidecar_destination(self):
        store = ArtworkStore(
            self.art_db, self.art_dir, protected_paths=(self.database,),
        )
        self.addCleanup(store.close)
        store.open()
        for sidecar in sqlite_sidecar_paths(self.database):
            self.assertTrue(store.is_export_protected(sidecar))
        for sidecar in sqlite_sidecar_paths(self.art_db):
            self.assertTrue(store.is_export_protected(sidecar))
            with self.assertRaises(Exception):
                store._ensure_file(sidecar, b"x")
        with self.assertRaises(Exception):
            store._ensure_file(Path(str(self.database) + "-wal"), b"x")

    def test_artwork_cache_cannot_be_catalogue_sidecar(self):
        write_flac(self.music / "one.flac", album="Unique Album",
                   artist="Artist", title="Track 1")
        code, out, err = run_bulk(
            "--music-dir", str(self.music), "--database", str(self.database),
            "--artwork-db", str(self.art_db),
            "--artwork-dir", str(self.database) + "-wal",
        )
        self.assertEqual(code, 2)
        self.assertIn("sidecar", err)


if __name__ == "__main__":
    unittest.main()
