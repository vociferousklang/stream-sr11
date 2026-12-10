import json
import unittest
from unittest.mock import patch

try:
    from . import test_local as legacy
except ImportError:  # discovered as a top-level module
    import test_local as legacy

from streamsr11.__main__ import jsonable
from streamsr11.library import (
    Album, Artist, BrowseContext, Genre, PaginationDiagnostics, PaginationResult, Track,
)
from streamsr11.local import LocalSession
from streamsr11.protocol import Frame, ProtocolError


def page(reply, total, rows):
    return Frame(reply, f"{total:04x}".encode() + json.dumps(rows, ensure_ascii=False).encode())


def payload(total, rows):
    return f"{total:04x}".encode() + json.dumps(rows, ensure_ascii=False).encode()


def track_rows(start, count):
    return [{"id": i, "title": f"Track {i}", "artist": "Artist"} for i in range(start, start + count)]


def album_rows(start, count):
    return [{"name": f"Album {i}", "count": 1} for i in range(start, start + count)]


def genre_rows(start, count):
    return [{"name": f"Genre {i}", "count": 1} for i in range(start, start + count)]


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.helper = legacy.LocalTests()

    def exchange(self, steps, action):
        return self.helper.exchange(self.helper.identity() + steps, action)

    def test_all_songs_complete_and_exact_requests(self):
        rows = track_rows(0, 8)
        steps = [
            (Frame("0401", b"0000"), [page("a401", 8, rows[:6])]),
            (Frame("0401", b"0006"), [page("a401", 8, rows[6:])]),
        ]
        result = self.exchange(steps, lambda s: s.all_songs(page_delay=0))
        self.assertIsInstance(result, PaginationResult)
        self.assertEqual(result.context, BrowseContext.ALL_SONGS)
        self.assertTrue(result.complete)
        self.assertEqual(result.reported_total, 8)
        self.assertEqual(result.retrieved_count, 8)
        self.assertEqual(result.pages, 2)
        self.assertEqual(result.diagnostics.offsets, (0, 6))
        self.assertEqual(result.diagnostics.page_sizes, (6, 2))
        self.assertIsInstance(result.rows[0], Track)
        self.assertEqual(result.rows[0].metadata["title"], "Track 0")

    def test_albums_complete(self):
        rows = album_rows(0, 7)
        steps = [
            (Frame("0403", b"0000"), [page("a403", 7, rows[:6])]),
            (Frame("0403", b"0006"), [page("a403", 7, rows[6:])]),
        ]
        result = self.exchange(steps, lambda s: s.albums(page_delay=0))
        self.assertEqual(result.context, BrowseContext.ALBUM)
        self.assertTrue(result.complete)
        self.assertEqual(result.retrieved_count, 7)
        self.assertIsInstance(result.rows[0], Album)

    def test_album_tracks_exact_suffix_and_context(self):
        rows = track_rows(0, 8)
        album = "8260"
        steps = [
            (Frame("0413", b"00008260"), [page("a413", 8, rows[:6])]),
            (Frame("0413", b"00068260"), [page("a413", 8, rows[6:])]),
        ]
        result = self.exchange(steps, lambda s: s.album_tracks(album, page_delay=0))
        self.assertEqual(result.context, BrowseContext.ALBUM_TRACKS)
        self.assertTrue(result.complete)
        self.assertEqual(result.rows[0].album, album)

    def test_album_tracks_with_punctuation(self):
        album = "Windmillkeeper {25th Anniversary Blu-ray}"
        rows = [{"id": 1006, "title": "Dusty Gate", "artist": "Stonemeadow"}]
        expected = Frame("0413", b"0000" + album.encode("ascii"))
        result = self.exchange([(expected, [page("a413", 1, rows)])],
                               lambda s: s.album_tracks(album, page_delay=0))
        self.assertTrue(result.complete)
        self.assertEqual(result.rows[0].title, "Dusty Gate")

    def test_album_tracks_utf8_capture_exact_wire_and_multipage(self):
        # Capture evidence: the official iPhone app selected
        # "Bend\u2010Able Keepsakes" (U+2010, not an ASCII hyphen) and sent three
        # 33-byte album-track requests with offsets 0, 6 and 12.  The length
        # field 0021 counts the 25 payload bytes (4 offset + 21 UTF-8 name).
        album = "Bend\u2010Able Keepsakes"
        observed = (
            b"041300210000Bend\xe2\x80\x90Able Keepsakes",
            b"041300210006Bend\xe2\x80\x90Able Keepsakes",
            b"04130021000cBend\xe2\x80\x90Able Keepsakes",
        )
        rows = track_rows(0, 17)
        steps = [
            (Frame("0413", b"0000" + album.encode("utf-8")),
             [page("a413", 17, rows[0:6])]),
            (Frame("0413", b"0006" + album.encode("utf-8")),
             [page("a413", 17, rows[6:12])]),
            (Frame("0413", b"000c" + album.encode("utf-8")),
             [page("a413", 17, rows[12:17])]),
        ]
        for (expected, _replies), wire in zip(steps, observed):
            self.assertEqual(len(wire), 33)
            self.assertEqual(expected.encode(), wire)

        result = self.exchange(steps, lambda s: s.album_tracks(album, page_delay=0))
        self.assertEqual(result.context, BrowseContext.ALBUM_TRACKS)
        self.assertTrue(result.complete)
        self.assertEqual(result.reported_total, 17)
        self.assertEqual(result.retrieved_count, 17)
        self.assertEqual(result.pages, 3)
        self.assertEqual(result.diagnostics.offsets, (0, 6, 12))
        self.assertEqual(result.diagnostics.page_sizes, (6, 6, 5))
        self.assertEqual(result.rows[0].album, album)
        self.assertEqual(result.rows[-1].album, album)
        self.assertNotEqual(result.rows[0].album, "Bend-Able Keepsakes")

    def test_album_tracks_broader_unicode_is_offline_only(self):
        # Offline test only: the capture covers U+2010, not arbitrary Unicode.
        album = "Caf\u00e9"
        rows = [{"id": 1006, "title": "Dusty Gate", "artist": "Stonemeadow"}]
        expected = Frame("0413", b"0000" + album.encode("utf-8"))
        result = self.exchange([(expected, [page("a413", 1, rows)])],
                               lambda s: s.album_tracks(album, page_delay=0))
        self.assertTrue(result.complete)
        self.assertEqual(result.rows[0].album, album)

    def test_genres_complete(self):
        rows = genre_rows(0, 7)
        steps = [
            (Frame("0404", b"0000"), [page("a404", 7, rows[:6])]),
            (Frame("0404", b"0006"), [page("a404", 7, rows[6:])]),
        ]
        result = self.exchange(steps, lambda s: s.genres(page_delay=0))
        self.assertEqual(result.context, BrowseContext.GENRE)
        self.assertTrue(result.complete)
        self.assertIsInstance(result.rows[0], Genre)

    def test_genre_tracks_exact_suffix(self):
        rows = track_rows(0, 8)
        steps = [
            (Frame("0414", b"0000Jazz"), [page("a414", 8, rows[:6])]),
            (Frame("0414", b"0006Jazz"), [page("a414", 8, rows[6:])]),
        ]
        result = self.exchange(steps, lambda s: s.genre_tracks("Jazz", page_delay=0))
        self.assertEqual(result.context, BrowseContext.GENRE_TRACKS)
        self.assertTrue(result.complete)
        self.assertEqual(result.retrieved_count, 8)

    def test_genre_tracks_utf8_capture_exact_wire_and_pagination(self):
        # Capture evidence: the official app browsed the genre
        # "\u0414\u0436\u0430\u0437" and sent three 20-byte genre-track requests
        # with offsets 0, 6 and 12.  The length field 0014 counts the 12
        # payload bytes (4 offset + 8 UTF-8 name), not a character count.
        genre = "\u0414\u0436\u0430\u0437"
        observed = (
            b"041400140000\xd0\x94\xd0\xb6\xd0\xb0\xd0\xb7",
            b"041400140006\xd0\x94\xd0\xb6\xd0\xb0\xd0\xb7",
            b"04140014000c\xd0\x94\xd0\xb6\xd0\xb0\xd0\xb7",
        )
        observed_ids = (
            2430, 2433, 2445, 2442, 2441, 2439,
            2428, 2435, 2434, 2444, 2432, 2437,
            2438, 2436, 2429, 2431, 2443, 2440,
        )
        rows = [
            {"id": track_id, "title": f"Track {track_id}", "artist": "Artist"}
            for track_id in observed_ids
        ]
        steps = [
            (Frame("0414", b"0000" + genre.encode("utf-8")),
             [page("a414", 18, rows[0:6])]),
            (Frame("0414", b"0006" + genre.encode("utf-8")),
             [page("a414", 18, rows[6:12])]),
            (Frame("0414", b"000c" + genre.encode("utf-8")),
             [page("a414", 18, rows[12:18])]),
        ]
        for (expected, _replies), wire in zip(steps, observed):
            self.assertEqual(len(wire), 20)
            self.assertEqual(expected.encode(), wire)

        result = self.exchange(steps, lambda s: s.genre_tracks(genre, page_delay=0))
        self.assertEqual(result.context, BrowseContext.GENRE_TRACKS)
        self.assertTrue(result.complete)
        self.assertEqual(result.reported_total, 18)
        self.assertEqual(result.retrieved_count, 18)
        self.assertEqual(result.pages, 3)
        self.assertEqual(result.diagnostics.offsets, (0, 6, 12))
        self.assertEqual(result.diagnostics.page_sizes, (6, 6, 6))
        self.assertEqual(tuple(row.id for row in result.rows), observed_ids)

    def test_genre_tracks_broader_unicode_is_offline_only(self):
        # Offline test only: the capture covers the observed Cyrillic genre
        # above, not arbitrary Unicode.
        genre = "\u30b8\u30e3\u30ba"
        rows = [{"id": 1006, "title": "Vela", "artist": "Artist"}]
        expected = Frame("0414", b"0000" + genre.encode("utf-8"))
        result = self.exchange([(expected, [page("a414", 1, rows)])],
                               lambda s: s.genre_tracks(genre, page_delay=0))
        self.assertTrue(result.complete)
        self.assertEqual(result.rows[0].id, 1006)

    def test_artist_list_typed(self):
        rows = [{"name": "7oak", "count": 1}, {"name": "Other", "count": 2}]
        result = self.exchange([(Frame("0402", b"0000"), [page("a402", 2, rows)])],
                               lambda s: s.artist_list(page_delay=0))
        self.assertEqual(result.context, BrowseContext.ARTIST)
        self.assertTrue(result.complete)
        self.assertIsInstance(result.rows[0], Artist)

    def test_artist_tracks_typed_and_exact_suffix(self):
        rows = track_rows(0, 8)
        artist = "Marlow Fenderquist"
        steps = [
            (Frame("0412", b"0000" + artist.encode()), [page("a412", 8, rows[:6])]),
            (Frame("0412", b"0006" + artist.encode()), [page("a412", 8, rows[6:])]),
        ]
        result = self.exchange(steps, lambda s: s.artist_tracks(artist, page_delay=0))
        self.assertEqual(result.context, BrowseContext.ARTIST_TRACKS)
        self.assertTrue(result.complete)
        self.assertEqual(result.retrieved_count, 8)
        self.assertIsInstance(result.rows[0], Track)

    def test_artist_tracks_utf8_capture_exact_wire_and_pagination(self):
        # Capture evidence: two observed 87-byte artist-track
        # requests for this exact UTF-8 artist name.  The 0057 length field
        # counts the 75 UTF-8 name bytes plus the 8-byte header and 4-byte
        # offset; it is not a character count.
        artist = ("Olle Sand\u00e9rus, Nils Hedmann, Sture Lindgren, "
                  "Ivar Ekstrand & Rolf Petersen")
        observed = (
            b"041200570000Olle Sand\xc3\xa9rus, Nils Hedmann, Sture Lindgren, "
            b"Ivar Ekstrand & Rolf Petersen",
            b"041200570006Olle Sand\xc3\xa9rus, Nils Hedmann, Sture Lindgren, "
            b"Ivar Ekstrand & Rolf Petersen",
        )
        observed_ids = (
            2537, 2530, 2531, 2535, 2529, 2528,
            2532, 2534, 2526, 2527, 2536,
        )
        rows = [
            {"id": track_id, "title": f"Track {track_id}", "artist": artist}
            for track_id in observed_ids
        ]
        steps = [
            (Frame("0412", b"0000" + artist.encode("utf-8")),
             [page("a412", 11, rows[0:6])]),
            (Frame("0412", b"0006" + artist.encode("utf-8")),
             [page("a412", 11, rows[6:11])]),
        ]
        for (expected, _replies), wire in zip(steps, observed):
            self.assertEqual(len(wire), 87)
            self.assertEqual(expected.encode(), wire)

        result = self.exchange(steps, lambda s: s.artist_tracks(artist, page_delay=0))
        self.assertEqual(result.context, BrowseContext.ARTIST_TRACKS)
        self.assertTrue(result.complete)
        self.assertEqual(result.reported_total, 11)
        self.assertEqual(result.retrieved_count, 11)
        self.assertEqual(result.pages, 2)
        self.assertEqual(result.diagnostics.offsets, (0, 6))
        self.assertEqual(result.diagnostics.page_sizes, (6, 5))
        self.assertEqual(tuple(row.id for row in result.rows), observed_ids)
        self.assertTrue(all(row.artist == artist for row in result.rows))
        self.assertTrue(all(row.metadata["artist"] == artist for row in result.rows))

    def test_artist_tracks_broader_unicode_is_offline_only(self):
        # Offline test only: the capture covers the observed artist name above,
        # not arbitrary Unicode.
        artist = "Fj\u00f6rd"
        rows = [{"id": 1006, "title": "Vela", "artist": artist}]
        expected = Frame("0412", b"0000" + artist.encode("utf-8"))
        result = self.exchange([(expected, [page("a412", 1, rows)])],
                               lambda s: s.artist_tracks(artist, page_delay=0))
        self.assertTrue(result.complete)
        self.assertEqual(result.rows[0].artist, artist)
        self.assertEqual(result.rows[0].metadata["artist"], artist)

    def test_artist_tracks_incomplete_partial(self):
        first = track_rows(0, 6)
        with patch.object(LocalSession, "_request",
                          side_effect=[payload(12, first), TimeoutError("timed out")]):
            result = LocalSession("127.0.0.1").artist_tracks("Artist", page_delay=0)
        self.assertFalse(result.complete)
        self.assertEqual(result.reason, "timeout")
        self.assertEqual(result.context, BrowseContext.ARTIST_TRACKS)

    def test_empty_catalogue_complete(self):
        result = self.exchange([(Frame("0401", b"0000"), [page("a401", 0, [])])],
                               lambda s: s.all_songs(page_delay=0))
        self.assertTrue(result.complete)
        self.assertEqual(result.retrieved_count, 0)
        self.assertEqual(result.pages, 1)

    def test_large_catalogue_complete(self):
        rows = track_rows(0, 18)
        steps = [
            (Frame("0401", f"{offset:04x}".encode()), [page("a401", 18, rows[offset:offset + 6])])
            for offset in range(0, 18, 6)
        ]
        result = self.exchange(steps, lambda s: s.all_songs(page_delay=0))
        self.assertTrue(result.complete)
        self.assertEqual(result.retrieved_count, 18)
        self.assertEqual(result.pages, 3)

    def test_repeated_page_partial(self):
        rows = track_rows(0, 6)
        with patch.object(LocalSession, "_request", side_effect=[payload(12, rows), payload(12, rows)]):
            result = LocalSession("127.0.0.1").all_songs(page_delay=0)
        self.assertFalse(result.complete)
        self.assertEqual(result.reason, "repeated_page")
        self.assertTrue(result.diagnostics.repeated_page)
        self.assertEqual(result.retrieved_count, 6)
        self.assertEqual(result.reported_total, 12)

    def test_duplicate_ids_partial(self):
        first = track_rows(0, 6)
        second = track_rows(5, 6)
        with patch.object(LocalSession, "_request", side_effect=[payload(12, first), payload(12, second)]):
            result = LocalSession("127.0.0.1").all_songs(page_delay=0)
        self.assertFalse(result.complete)
        self.assertEqual(result.reason, "duplicate_id")
        self.assertIn(5, result.diagnostics.duplicate_ids)
        self.assertEqual(result.retrieved_count, 6)

    def test_inconsistent_total_partial(self):
        first = track_rows(0, 6)
        second = track_rows(6, 6)
        with patch.object(LocalSession, "_request", side_effect=[payload(12, first), payload(13, second)]):
            result = LocalSession("127.0.0.1").all_songs(page_delay=0)
        self.assertFalse(result.complete)
        self.assertEqual(result.reason, "inconsistent_total")
        self.assertEqual(result.retrieved_count, 6)
        self.assertEqual(result.reported_total, 12)

    def test_no_progress_partial(self):
        first = track_rows(0, 6)
        with patch.object(LocalSession, "_request", side_effect=[payload(12, first), payload(12, [])]):
            result = LocalSession("127.0.0.1").all_songs(page_delay=0)
        self.assertFalse(result.complete)
        self.assertEqual(result.reason, "no_progress")
        self.assertEqual(result.retrieved_count, 6)

    def test_short_page_before_total_partial(self):
        first = track_rows(0, 3)
        with patch.object(LocalSession, "_request", return_value=payload(12, first)):
            result = LocalSession("127.0.0.1").all_songs(page_delay=0)
        self.assertFalse(result.complete)
        self.assertEqual(result.reason, "short_page_before_total")
        self.assertEqual(result.retrieved_count, 3)

    def test_timeout_partial(self):
        first = track_rows(0, 6)
        with patch.object(LocalSession, "_request", side_effect=[payload(12, first), TimeoutError("timed out")]):
            result = LocalSession("127.0.0.1").all_songs(page_delay=0)
        self.assertFalse(result.complete)
        self.assertEqual(result.reason, "timeout")
        self.assertEqual(result.retrieved_count, 6)
        self.assertEqual(result.reported_total, 12)

    def test_cancellation_partial(self):
        first = track_rows(0, 6)
        state = {"pages": 0}

        def progress(_retrieved, _total, pages):
            state["pages"] = pages

        def cancel():
            return state["pages"] >= 1

        with patch.object(LocalSession, "_request", return_value=payload(12, first)):
            result = LocalSession("127.0.0.1").all_songs(page_delay=0, progress=progress, cancel=cancel)
        self.assertFalse(result.complete)
        self.assertEqual(result.reason, "cancelled")
        self.assertEqual(result.retrieved_count, 6)

    def test_progress_reports(self):
        rows = track_rows(0, 8)
        calls = []
        steps = [
            (Frame("0401", b"0000"), [page("a401", 8, rows[:6])]),
            (Frame("0401", b"0006"), [page("a401", 8, rows[6:])]),
        ]
        result = self.exchange(steps, lambda s: s.all_songs(
            page_delay=0, progress=lambda retrieved, total, pages: calls.append((retrieved, total, pages))))
        self.assertTrue(result.complete)
        self.assertEqual(calls, [(6, 8, 1), (8, 8, 2)])

    def test_malformed_json_raises(self):
        with patch.object(LocalSession, "_request", return_value=b"0001{"):
            with self.assertRaises(ProtocolError):
                LocalSession("127.0.0.1").all_songs(page_delay=0)

    def test_invalid_track_schema_raises(self):
        bad = [{"id": "not-an-int", "title": "x", "artist": "y"}]
        with patch.object(LocalSession, "_request", return_value=payload(1, bad)):
            with self.assertRaises(ProtocolError):
                LocalSession("127.0.0.1").all_songs(page_delay=0)

    def test_page_too_large_raises(self):
        rows = track_rows(0, 7)
        with patch.object(LocalSession, "_request", return_value=payload(7, rows)):
            with self.assertRaises(ProtocolError):
                LocalSession("127.0.0.1").all_songs(page_delay=0)

    def test_unicode_response_preserved(self):
        rows = [{"id": 2606, "title": "’Round About Twilight", "artist": "Abe Colley & The Jazz Lantengers"}]
        with patch.object(LocalSession, "_request", return_value=payload(1, rows)):
            result = LocalSession("127.0.0.1").all_songs(page_delay=0)
        self.assertEqual(result.rows[0].title, "’Round About Twilight")
        self.assertEqual(result.rows[0].metadata["artist"], "Abe Colley & The Jazz Lantengers")

    def test_genre_tracks_rejects_empty_and_nul_names(self):
        session = LocalSession("127.0.0.1")
        for name in ("", "Jazz\x00", None):
            with self.subTest(name=name), \
                 patch.object(session, "_request") as request:
                with self.assertRaises(ValueError):
                    session.genre_tracks(name)
                request.assert_not_called()

    def test_genre_tracks_frame_byte_limit_preserved(self):
        # The existing frame builder still rejects a name whose UTF-8 bytes
        # push the frame past the four-hex length field, before any send.
        genre = "\u0416" * 32762  # 65,524 UTF-8 name bytes
        session = LocalSession("127.0.0.1")
        session.identified = True
        sent = []

        class Sock:
            def settimeout(self, _value):
                pass

            def sendall(self, data):
                sent.append(data)

        session.sock = Sock()
        with self.assertRaises(ProtocolError):
            session.genre_tracks(genre, page_delay=0)
        self.assertEqual(sent, [])

    def test_duplicate_album_names_are_allowed(self):
        rows = [{"name": "Same", "count": 1}, {"name": "Same", "count": 2}]
        with patch.object(LocalSession, "_request", return_value=payload(2, rows)):
            result = LocalSession("127.0.0.1").albums(page_delay=0)
        self.assertTrue(result.complete)
        self.assertEqual(result.retrieved_count, 2)


    def test_jsonable_pagination_result(self):
        result = PaginationResult(
            context=BrowseContext.ALL_SONGS,
            rows=(Track(1, "Title", "Artist"),),
            reported_total=1,
            retrieved_count=1,
            pages=1,
            complete=True,
            reason=None,
            diagnostics=PaginationDiagnostics(),
        )
        data = jsonable(result)
        json.dumps(data)
        self.assertEqual(data["context"], "all_songs")
        self.assertEqual(data["rows"][0]["title"], "Title")

    def test_all_songs_discrepancy_partial(self):
        total = 2979
        pages = []
        rows = []
        for page_index in range(315):
            start = page_index * 6
            batch = track_rows(start, 6)
            rows.extend(batch)
            pages.append(payload(total, batch))
        pages.append(TimeoutError("timed out"))
        with patch.object(LocalSession, "_request", side_effect=pages):
            result = LocalSession("127.0.0.1").all_songs(page_delay=0, deadline_seconds=60)
        self.assertFalse(result.complete)
        self.assertEqual(result.reason, "timeout")
        self.assertEqual(result.reported_total, 2979)
        self.assertEqual(result.retrieved_count, 1890)
        self.assertEqual(result.pages, 315)
        self.assertEqual(result.completeness.reason, "timeout")


if __name__ == "__main__":
    unittest.main()
